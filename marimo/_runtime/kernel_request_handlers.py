# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import contextlib
import itertools
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from marimo import _loggers
from marimo._messaging.context import (
    http_request_context,
    run_id_context,
)
from marimo._messaging.notebook.document import (
    NotebookDocument,
    notebook_document_context,
)
from marimo._messaging.notebook.outputs import notebook_outputs_context
from marimo._messaging.notification import (
    CompletedRunNotification,
    FunctionCallResultNotification,
)
from marimo._messaging.notification_utils import broadcast_notification
from marimo._plugins.ui._impl.anywidget.init import WIDGET_COMM_MANAGER
from marimo._plugins.ui._impl.comm import MarimoComm
from marimo._runtime.commands import (
    CancelRunCommand,
    CreateNotebookCommand,
    DebugCellCommand,
    DeleteCellCommand,
    EditCellsCommand,
    ExecuteCellsCommand,
    ExecuteScratchpadCommand,
    ExecuteStaleCellsCommand,
    InstallPackagesCommand,
    InvokeFunctionCommand,
    ModelCommand,
    RenameNotebookCommand,
    StopKernelCommand,
    SyncGraphCommand,
    UpdateAgentAttachmentsCommand,
    UpdateCellConfigCommand,
    UpdateUIElementCommand,
    UpdateUserConfigCommand,
)
from marimo._runtime.context import safe_get_context
from marimo._runtime.context.kernel_context import KernelRuntimeContext
from marimo._runtime.redirect_streams import stdin_context
from marimo._types.ids import UIElementId, WidgetModelId

if TYPE_CHECKING:
    from collections.abc import Iterator

    from marimo._runtime.context.types import RuntimeContext
    from marimo._runtime.request_router import RequestRouter
    from marimo._runtime.runtime import Kernel

LOGGER = _loggers.marimo_logger()


@dataclass
class _CommandCycle:
    run_id: str
    owner: asyncio.Task[object] | None
    active: bool = True
    outcome: Literal["succeeded", "failed", "interrupted"] = "succeeded"
    error: str | None = None


_COMMAND_CYCLE: ContextVar[_CommandCycle | None] = ContextVar(
    "command_cycle", default=None
)


class KernelRequestHandlers:
    """Kernel-owned command handlers.

    These handlers wrap kernel methods with cross-cutting concerns
    (request context, completion notifications) before delegating.
    """

    def __init__(self, kernel: Kernel) -> None:
        self._kernel = kernel

    def register(self, router: RequestRouter) -> None:
        router.register(CreateNotebookCommand, self._handle_instantiate)
        router.register(DeleteCellCommand, self._handle_delete_cell)
        router.register(ExecuteCellsCommand, self._handle_execute_multiple)
        router.register(SyncGraphCommand, self._handle_sync_graph)
        router.register(EditCellsCommand, self._handle_edit_cells)
        router.register(
            ExecuteScratchpadCommand, self._handle_execute_scratchpad
        )
        router.register(ExecuteStaleCellsCommand, self._handle_execute_stale)
        router.register(InstallPackagesCommand, self._handle_install)
        router.register(InvokeFunctionCommand, self._handle_function_call)
        router.register(DebugCellCommand, self._handle_pdb_request)
        router.register(RenameNotebookCommand, self._handle_rename)
        router.register(UpdateCellConfigCommand, self._handle_cell_config)
        router.register(
            UpdateUIElementCommand, self._handle_set_ui_element_value
        )
        router.register(ModelCommand, self._handle_receive_model_message)
        router.register(UpdateUserConfigCommand, self._handle_set_user_config)
        router.register(
            UpdateAgentAttachmentsCommand, self._handle_agent_attachments
        )
        router.register(StopKernelCommand, self._handle_stop)
        router.register(CancelRunCommand, self._handle_cancel_run)

    @contextlib.contextmanager
    def _run_context(self, run_id: str | None = None) -> Iterator[None]:
        """Own one command's propagation through its final notification."""
        parent = _COMMAND_CYCLE.get()
        owner = asyncio.current_task()
        runtime_context = safe_get_context()
        scheduler = (
            runtime_context.active_scheduler
            if isinstance(runtime_context, KernelRuntimeContext)
            else None
        )
        # Copied context is provenance, not ownership. Only this task and
        # evaluations awaited by the reactive scheduler can extend the cycle.
        if (
            parent is not None
            and parent.active
            and (
                parent.owner is owner
                or scheduler is not None
                and scheduler.owns_task(owner)
            )
        ):
            cycle, nested = parent, True
            context = run_id_context(parent.run_id)
        else:
            context = run_id_context(run_id)
            cycle, nested = _CommandCycle(context.run_id, owner), False
        token = _COMMAND_CYCLE.set(cycle)
        try:
            with context:
                try:
                    yield
                except BaseException as exc:
                    if isinstance(
                        exc, (KeyboardInterrupt, asyncio.CancelledError)
                    ):
                        cycle.outcome = "interrupted"
                    elif cycle.outcome != "interrupted":
                        cycle.outcome = "failed"
                    cycle.error = str(exc) or type(exc).__name__
                    raise
                finally:
                    if not nested:
                        cycle.active = False
                        self._kernel.stream.flush_console()
                        broadcast_notification(
                            CompletedRunNotification(
                                run_id=cycle.run_id,
                                outcome=cycle.outcome,
                                error=cycle.error,
                            )
                        )
        finally:
            _COMMAND_CYCLE.reset(token)

    def _interrupt_cycle(self) -> None:
        """Record that the current command's work did not run to completion."""
        cycle = _COMMAND_CYCLE.get()
        assert cycle is not None
        cycle.outcome = "interrupted"

    async def _handle_cancel_run(self, request: CancelRunCommand) -> None:
        """End a run the control loop cancelled before it executed."""
        with self._run_context(request.run_id):
            cycle = _COMMAND_CYCLE.get()
            assert cycle is not None
            # Issued from inside another command, as code mode can, the
            # cancellation names a run that is not this cycle.
            if cycle.run_id == request.run_id:
                self._interrupt_cycle()

    async def _handle_delete_cell(self, request: DeleteCellCommand) -> None:
        with self._run_context():
            await self._kernel.delete_cell(request)

    async def _handle_cell_config(
        self, request: UpdateCellConfigCommand
    ) -> None:
        with self._run_context():
            await self._kernel.set_cell_config(request)

    async def _handle_edit_cells(self, request: EditCellsCommand) -> None:
        with self._run_context():
            await self._kernel.edit_cells(request)

    async def _handle_instantiate(
        self, request: CreateNotebookCommand
    ) -> None:
        with self._run_context(), http_request_context(request.request):
            await self._kernel.instantiate(request)

    async def _handle_execute_multiple(
        self, request: ExecuteCellsCommand
    ) -> None:
        with (
            self._run_context(request.run_id),
            stdin_context(request.allow_stdin),
            http_request_context(request.request),
        ):
            discarded = await self._kernel.run(
                request.execution_requests,
                discard_after_interrupt=request.run_id is None,
            )
            if discarded:
                self._interrupt_cycle()

    async def _handle_sync_graph(self, request: SyncGraphCommand) -> None:
        with self._run_context(), http_request_context(None):
            await self._kernel.sync_graph(
                request.cells, request.run_ids, request.delete_ids
            )

    async def _handle_execute_scratchpad(
        self, request: ExecuteScratchpadCommand
    ) -> None:
        doc = (
            NotebookDocument(list(request.notebook_cells))
            if request.notebook_cells is not None
            else None
        )
        with (
            self._run_context(request.run_id),
            stdin_context(request.allow_stdin),
            notebook_document_context(doc),
            notebook_outputs_context(request.cell_outputs),
            http_request_context(request.request),
        ):
            await self._kernel.run_scratchpad(
                request.code, code_fingerprint=request.code_fingerprint
            )

    async def _handle_execute_stale(
        self, request: ExecuteStaleCellsCommand
    ) -> None:
        with self._run_context(), http_request_context(request.request):
            await self._kernel.run_stale_cells()

    async def _handle_install(self, request: InstallPackagesCommand) -> None:
        with self._run_context():
            await self._kernel.packages_callbacks.install_missing_packages(
                request
            )

    async def _handle_set_ui_element_value(
        self, request: UpdateUIElementCommand
    ) -> None:
        with self._run_context(), http_request_context(request.request):
            await self._kernel.set_ui_element_value(
                request, notify_frontend=False
            )

    async def _handle_pdb_request(self, request: DebugCellCommand) -> None:
        await self._kernel.pdb_request(request.cell_id)

    async def _handle_rename(self, request: RenameNotebookCommand) -> None:
        with self._run_context():
            await self._kernel.rename_file(request.filename)

    def _resolve_model_context_chain(
        self, model_id: WidgetModelId
    ) -> list[KernelRuntimeContext]:
        """Return ``[owner_ctx, ..., current_ctx]`` when the comm belongs to
        an active embedded child of the current runtime context, else ``[]``.
        """
        current_ctx = safe_get_context()
        if not isinstance(current_ctx, KernelRuntimeContext):
            return []

        comm = WIDGET_COMM_MANAGER.comms.get(model_id)
        if not isinstance(comm, MarimoComm):
            return []

        owner_ctx = comm.runtime_context
        if (
            not isinstance(owner_ctx, KernelRuntimeContext)
            or owner_ctx is current_ctx
        ):
            return []

        chain: list[KernelRuntimeContext] = [owner_ctx]
        node: RuntimeContext = owner_ctx
        while node is not current_ctx:
            parent = node.parent
            if (
                parent is None
                or node not in parent.children
                or not isinstance(parent, KernelRuntimeContext)
            ):
                return []
            chain.append(parent)
            node = parent
        return chain

    async def _refresh_embedded_parents(
        self, context_chain: list[KernelRuntimeContext]
    ) -> None:
        """Refresh parent cells that embed each child in ``context_chain``."""
        for child_ctx, parent_ctx in itertools.pairwise(context_chain):
            if child_ctx._app is None:
                continue
            parent_kernel = parent_ctx._kernel
            with parent_ctx.install():
                referring_cells = parent_kernel._find_app_referring_cells(
                    child_ctx._app._app
                )
                if not referring_cells:
                    continue
                if parent_kernel.reactive_execution_mode == "autorun":
                    await parent_kernel._run_cells(referring_cells)
                else:
                    parent_kernel.graph.set_stale(referring_cells)
                    await parent_kernel._run_cells(set())

    async def _handle_receive_model_message(
        self, request: ModelCommand
    ) -> None:
        with self._run_context():
            context_chain = self._resolve_model_context_chain(request.model_id)
            owner_ctx = context_chain[0] if context_chain else None
            owner_kernel = (
                owner_ctx._kernel if owner_ctx is not None else self._kernel
            )

            with (
                owner_ctx.install()
                if owner_ctx is not None
                else contextlib.nullcontext()
            ):
                ui_element_id, state = (
                    WIDGET_COMM_MANAGER.receive_comm_message(request)
                )

            # Directly handle the UI element update instead of
            # re-enqueuing it as a separate command. Re-enqueuing
            # caused Model+UI interleaving that the batch merger
            # couldn't collapse (different types), leading to every
            # drag tick getting its own full cell re-execution.
            if ui_element_id and state:
                await self._kernel.set_ui_element_value(
                    UpdateUIElementCommand.from_ids_and_values(
                        [(UIElementId(ui_element_id), state)]
                    ),
                    notify_frontend=False,
                )

            if owner_kernel.state_updates:
                # Callbacks during message processing (e.g. widget observe
                # or custom message handlers) may have called mo.state
                # setters. Process those pending state updates in the owning
                # kernel, then refresh any enclosing embedding cells.
                with (
                    owner_ctx.install()
                    if owner_ctx is not None
                    else contextlib.nullcontext()
                ):
                    await owner_kernel._run_cells(set())
                await self._refresh_embedded_parents(context_chain)
            elif (
                owner_kernel is not self._kernel and self._kernel.state_updates
            ):
                await self._kernel._run_cells(set())

    async def _handle_function_call(
        self, request: InvokeFunctionCommand
    ) -> None:
        with self._run_context():
            status, ret, found = await self._kernel.function_call_request(
                request
            )
            LOGGER.debug("Function returned with status %s", status)
            broadcast_notification(
                FunctionCallResultNotification(
                    function_call_id=request.function_call_id,
                    return_value=ret,
                    status=status,
                    found=found,
                ),
            )

    async def _handle_set_user_config(
        self, request: UpdateUserConfigCommand
    ) -> None:
        self._kernel.set_user_config(request)

    async def _handle_agent_attachments(
        self, request: UpdateAgentAttachmentsCommand
    ) -> None:
        self._kernel.agent_connections.update(request.attachments)
        if self._kernel.lazy() and self._kernel.state_updates:
            with self._run_context():
                await self._kernel._run_cells(set())

    async def _handle_stop(self, request: StopKernelCommand) -> None:
        del request
