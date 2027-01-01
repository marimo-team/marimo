# Copyright 2026 Marimo. All rights reserved.
"""Work with notebooks served by a marimo host."""

from __future__ import annotations

from typing import TYPE_CHECKING, Self
from uuid import uuid4

from msgspec import UNSET

from marimo._client.events import (
    catalog_event,
    notebook_event,
    subscribe,
)
from marimo._client.request import HttpSender, path_segment
from marimo._client.transport import Transport, send
from marimo._core import protocol
from marimo._core.protocol.api import Host, Notebook

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping, Sequence
    from contextlib import AbstractAsyncContextManager
    from types import TracebackType


def _key(value: str | None) -> str:
    return str(uuid4()) if value is None else value


class HostClient:
    """Connect to a host and access the notebooks it serves.

    Each command opens and closes its own connection. Use `async with`
    to limit the lifetime of a client and its notebooks if needed.

    Requests get a fresh `idempotency_key` by default. If you plan to
    retry a request, supply the same key and arguments on every attempt
    so the host can recognize it within its retry window.
    """

    def __init__(self, sender: HttpSender) -> None:
        self._sender = sender

    @classmethod
    def connect(
        cls,
        url: str,
        *,
        token: str,
        transport: Transport = send,
    ) -> Self:
        """Create a client from the host's API URL and bearer token.

        For example, a local host might serve its API at
        `http://127.0.0.1:2718/api/marimo/v1`. The first request opens
        the connection.

        To run against an in-process host, pass a `transport` that takes
        a `Request` and returns an async context manager for its `Response`.
        """
        return cls(HttpSender(url, token, transport))

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._sender.closed = True

    def notebook(self, notebook: str | protocol.Notebook) -> NotebookClient:
        """Select a notebook by ID or catalog record without making a request."""
        notebook_id = notebook if isinstance(notebook, str) else notebook.id
        return NotebookClient(self._sender, protocol.NotebookId(notebook_id))

    def events(
        self,
        *,
        kinds: Sequence[protocol.ObjectKind] | None = None,
        cursor: str | None = None,
    ) -> AbstractAsyncContextManager[
        AsyncIterator[protocol.CatalogStreamEvent]
    ]:
        """Read the host's catalog and follow changes.

        To list known notebooks, pass `kinds=["notebook"]` and read until
        `ReadyEvent`. Keep reading to see changes as projects are indexed.

        The client tries to resume after a disconnect. To resume later,
        pass the last event ID as `cursor` with the same host and filters.
        On `ResetEvent`, discard prior records and read the new snapshot.
        """
        return subscribe(
            self._sender,
            "/events",
            catalog_event,
            kinds=kinds,
            cursor=cursor,
        )

    async def create(
        self,
        project_id: str,
        *,
        path: str | None = None,
        name: str | None = None,
        idempotency_key: str | None = None,
    ) -> Host.Create.Result:
        """Create an empty notebook and return its catalog record.

        For a project with a root directory, supply a relative `path`.
        Otherwise, supply a `name` and let the host choose where to store it.
        """
        op = Host.Create
        return await self._sender.send(
            op,
            op.Call(
                headers=op.Headers(_key(idempotency_key)),
                body=protocol.CreateNotebookRequest(
                    project_id=protocol.ProjectId(project_id),
                    path=UNSET if path is None else path,
                    name=UNSET if name is None else name,
                ),
            ),
        )


class NotebookClient:
    """Work with one notebook for as long as its host client is open.

    Use `host.notebook(id)` to select a notebook. The `operations` field
    on its catalog record lists the requests the host permits.
    """

    def __init__(
        self, sender: HttpSender, notebook_id: protocol.NotebookId
    ) -> None:
        self._sender = sender
        self.id = notebook_id

    def events(
        self,
        *,
        kinds: Sequence[protocol.ObjectKind] | None = None,
        cursor: str | None = None,
        run_id: str | None = None,
    ) -> AbstractAsyncContextManager[
        AsyncIterator[protocol.NotebookStreamEvent]
    ]:
        """Read the notebook's current state and follow changes.

        Subscribe before submitting work so you can see even a run that
        finishes before `execute()` returns.

        ```python
        from marimo._client import protocol

        async with notebook.events(kinds=["run"]) as events:
            run = (await notebook.execute("1 + 1")).unwrap()
            async for event in events:
                if not isinstance(event, protocol.RunEvent):
                    continue
                if event.record.id != run.id:
                    continue
                state = event.record.state
                if isinstance(state, protocol.RunCompleted):
                    print(state.outcome)  # SucceededOutcome()
                    break
        ```

        If you already have a run ID, pass `run_id` to select that run,
        its executions and their items. To retain outputs, include
        `"execution"` in `kinds` and drop outputs when their execution
        is removed.

        As with `HostClient.events`, reuse a `cursor` only on the same
        stream with the same filters. Discard prior state on `ResetEvent`.
        """
        return subscribe(
            self._sender,
            f"/notebooks/{path_segment(self.id)}/events",
            notebook_event,
            kinds=kinds,
            cursor=cursor,
            run_id=run_id,
        )

    async def execute(
        self, code: str, *, idempotency_key: str | None = None
    ) -> Notebook.Execute.Result:
        """Submit Python code without adding a cell.

        The returned run may still be queued. Assignments stay local to
        this call, but changes to shared objects such as lists persist.
        """
        op = Notebook.Execute
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id),
                headers=op.Headers(_key(idempotency_key)),
                body=protocol.ExecuteRequest(code),
            ),
        )

    async def run(
        self,
        cells: Sequence[str | protocol.RequestedCell],
        *,
        idempotency_key: str | None = None,
    ) -> Notebook.Run.Result:
        """Submit cells by ID and return the accepted run.

        Pass `protocol.RequestedCell(cell.id, etag=cell.etag)` to require
        that a cell is unchanged. If any etag is stale, no cells run.
        Notebook settings determine which dependent cells also run.
        """
        if isinstance(cells, str):
            raise TypeError("Pass a sequence of cell IDs, such as ['c1']")
        requested = tuple(
            protocol.RequestedCell(protocol.CellId(cell))
            if isinstance(cell, str)
            else cell
            for cell in cells
        )
        op = Notebook.Run
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id),
                headers=op.Headers(_key(idempotency_key)),
                body=protocol.RunRequest(requested),
            ),
        )

    async def reply(
        self, input_id: str, value: str, *, idempotency_key: str | None = None
    ) -> Notebook.Reply.Result:
        """Answer a pending input prompt. The first accepted reply wins."""
        op = Notebook.Reply
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id, protocol.ItemId(input_id)),
                headers=op.Headers(_key(idempotency_key)),
                body=protocol.InputReplyRequest(value),
            ),
        )

    async def cancel(
        self, run_id: str, *, idempotency_key: str | None = None
    ) -> Notebook.Cancel.Result:
        """Request cancellation of one run without affecting other runs."""
        op = Notebook.Cancel
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id, protocol.RunId(run_id)),
                headers=op.Headers(_key(idempotency_key)),
            ),
        )

    async def start(
        self,
        *,
        decisions: Mapping[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> Notebook.Start.Result:
        """Return the existing runtime or start one.

        Unpack `status, runtime = result.unwrap()`. A 200 means the
        runtime already existed. A 202 means it is starting. In either
        case, check `runtime.state` for `protocol.RuntimeReady`.

        If the host needs a decision, call `start()` again with a new
        key and a `decisions` mapping from decision IDs to option IDs.
        """
        op = Notebook.Start
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id),
                headers=op.Headers(_key(idempotency_key)),
                body=protocol.StartRuntimeRequest(
                    UNSET if decisions is None else dict(decisions)
                ),
            ),
        )

    async def edit(
        self,
        changes: Sequence[protocol.Change],
        *,
        idempotency_key: str | None = None,
    ) -> Notebook.Edit.Result:
        """Apply changes in order. If any change fails, none take effect.

        The response includes the document and the versions of the
        affected cells. Call `save()` separately if the host requires it.
        """
        op = Notebook.Edit
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id),
                headers=op.Headers(_key(idempotency_key)),
                body=protocol.EditRequest(tuple(changes)),
            ),
        )

    async def save(
        self,
        *,
        if_match: str | None = None,
        decisions: Mapping[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> Notebook.Save.Result:
        """Save the notebook's current document.

        Pass `if_match=document.etag` to save only if the document is
        unchanged. The returned `document.saved_etag` identifies the
        revision written. If the host asks how to resolve a conflict,
        map each decision ID to an option ID in `decisions`.
        """
        op = Notebook.Save
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id),
                headers=op.Headers(_key(idempotency_key), if_match=if_match),
                body=protocol.SaveRequest(
                    UNSET if decisions is None else dict(decisions)
                ),
            ),
        )

    async def update(
        self,
        *,
        path: str | None = None,
        name: str | None = None,
        idempotency_key: str | None = None,
    ) -> Notebook.Update.Result:
        """Change the display name or move the file within its project.

        Supply `name`, a project-relative `path`, or both.
        """
        op = Notebook.Update
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id),
                headers=op.Headers(_key(idempotency_key)),
                body=protocol.UpdateNotebookRequest(
                    path=UNSET if path is None else path,
                    name=UNSET if name is None else name,
                ),
            ),
        )

    async def emit(
        self,
        event_type: str,
        data: protocol.JsonValue,
        *,
        idempotency_key: str | None = None,
    ) -> Notebook.Emit.Result:
        """Publish JSON under a namespaced event type such as `myapp.progress`."""
        op = Notebook.Emit
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id),
                headers=op.Headers(_key(idempotency_key)),
                body=protocol.EmitRequest(type=event_type, data=data),
            ),
        )

    async def interrupt(
        self, *, idempotency_key: str | None = None
    ) -> Notebook.Interrupt.Result:
        """Request an interrupt and cancel queued runs, keeping Python alive."""
        op = Notebook.Interrupt
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id),
                headers=op.Headers(_key(idempotency_key)),
            ),
        )

    async def restart(
        self, *, idempotency_key: str | None = None
    ) -> Notebook.Restart.Result:
        """Cancel outstanding runs and return the new runtime as it starts."""
        op = Notebook.Restart
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id),
                headers=op.Headers(_key(idempotency_key)),
            ),
        )

    async def stop(
        self, *, idempotency_key: str | None = None
    ) -> Notebook.Stop.Result:
        """Request shutdown for everyone using the notebook. Python state is lost."""
        op = Notebook.Stop
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id),
                headers=op.Headers(_key(idempotency_key)),
            ),
        )

    async def open(
        self, *, idempotency_key: str | None = None
    ) -> Notebook.Open.Result:
        """Show the notebook in the host's browser or editor.

        Opening a notebook may start a runtime. The response's `url`
        omits the host's bearer token.
        """
        op = Notebook.Open
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id),
                headers=op.Headers(_key(idempotency_key)),
            ),
        )

    async def delete(
        self, *, idempotency_key: str | None = None
    ) -> Notebook.Delete.Result:
        """Delete the notebook and its file. Stop its runtime first."""
        op = Notebook.Delete
        return await self._sender.send(
            op,
            op.Call(
                params=op.Params(self.id),
                headers=op.Headers(_key(idempotency_key)),
            ),
        )
