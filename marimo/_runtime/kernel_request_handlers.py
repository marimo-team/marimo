# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import contextlib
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
    ModelCallResultNotification,
    ModelWriteResultNotification,
)
from marimo._messaging.notification_utils import broadcast_notification
from marimo._plugins.ui._impl.anywidget.init import WIDGET_COMM_MANAGER
from marimo._runtime.commands import (
    CallModelCommand,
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
    SendModelCommand,
    StopKernelCommand,
    SyncGraphCommand,
    UpdateAgentAttachmentsCommand,
    UpdateCellConfigCommand,
    UpdateModelValueCommand,
    UpdateUIElementCommand,
    UpdateUserConfigCommand,
    WriteModelCommand,
)
from marimo._runtime.context import get_context, safe_get_context
from marimo._runtime.context.kernel_context import KernelRuntimeContext
from marimo._runtime.redirect_streams import stdin_context
from marimo._types.ids import RequestId, UIElementId

if TYPE_CHECKING:
    from collections.abc import Iterator

    from marimo._plugins.ui._impl.comm import MarimoComm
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
        router.register(CallModelCommand, self._handle_call_model)
        router.register(
            UpdateModelValueCommand, self._handle_update_model_value
        )
        router.register(WriteModelCommand, self._handle_write_model)
        router.register(SendModelCommand, self._handle_send_model)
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
        models = (
            runtime_context.ui_element_registry.models
            if runtime_context is not None
            else None
        )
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
                        if models is not None:
                            models.finish()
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

    async def _handle_call_model(self, request: CallModelCommand) -> None:
        with self._run_context(), http_request_context(request.request):
            models = get_context().ui_element_registry.models
            if models is None or not models.declares(
                request.model_id, request.function
            ):
                broadcast_notification(
                    ModelCallResultNotification(
                        call_id=request.call_id,
                        error="Unknown model function",
                        found=False,
                    )
                )
                return
            status, result, found = await self._kernel.function_call_request(
                InvokeFunctionCommand(
                    function_call_id=RequestId(request.call_id),
                    namespace=request.model_id,
                    function_name=request.function,
                    args=request.args,
                )
            )
            broadcast_notification(
                ModelCallResultNotification(
                    call_id=request.call_id,
                    result=result,
                    error=status.message,
                    found=found,
                )
            )

    async def _handle_update_model_value(
        self, request: UpdateModelValueCommand
    ) -> None:
        registry = get_context().ui_element_registry
        if registry.models is None:
            return
        element = registry.models.live_element(request.model_id)
        if element is None:
            return
        # A rerun can reuse the object ID while another view keeps the old model live.
        try:
            if registry.get_object(element._id) is not element:
                return
        except KeyError:
            return
        await self._handle_set_ui_element_value(
            UpdateUIElementCommand(
                object_ids=[element._id], values=[request.value]
            )
        )

    async def _write_comm(
        self, request: WriteModelCommand, comm: MarimoComm
    ) -> None:
        from marimo._plugins.ui._impl.from_anywidget import anywidget

        try:
            confirmed, changed = comm.write_traits(request)
        except Exception as exc:
            broadcast_notification(
                ModelWriteResultNotification(
                    write_id=request.write_id,
                    result=str(exc) or type(exc).__name__,
                )
            )
            return

        broadcast_notification(
            ModelWriteResultNotification(
                write_id=request.write_id,
                comm_id=comm.comm_id,
                result=confirmed.state,
                buffers=confirmed.buffers,
                buffer_paths=confirmed.buffer_paths,
            )
        )
        names: set[str] = set()
        if changed:
            names = {
                name
                for name, wrapper in get_context().ui_element_registry.iter_bindings()
                if isinstance(wrapper, anywidget)
                and wrapper.widget.comm is comm
            }
        if names or self._kernel.state_updates:
            await self._kernel.propagate_ui_changes(names, set())

    async def _handle_write_model(self, request: WriteModelCommand) -> None:
        with (
            self._run_context(request.write_id),
            http_request_context(request.request),
        ):
            ctx = get_context()
            models = ctx.ui_element_registry.models
            comm = WIDGET_COMM_MANAGER.get_live_comm(
                request.model_id, ctx.stream
            )
            if models is not None and comm is not None:
                await self._write_comm(request, comm)
                return
            try:
                if models is None:
                    raise ValueError(
                        "This kernel does not support model writes"
                    )
                if request.buffers or request.buffer_paths:
                    raise ValueError("This model does not accept buffers")
                element, cell_id, value = models.resolve(request)
            except ValueError as exc:
                broadcast_notification(
                    ModelWriteResultNotification(
                        write_id=request.write_id, result=str(exc)
                    )
                )
                return
            if value == element._value_frontend:
                models.report_value(element, request.write_id)
                return
            await self._kernel.apply_ui_updates(
                [(element, cell_id, value)],
                set(),
                notify_frontend=False,
                write_id=request.write_id,
            )

    async def _handle_send_model(self, request: SendModelCommand) -> None:
        with self._run_context(), http_request_context(request.request):
            comm = WIDGET_COMM_MANAGER.get_live_comm(
                request.model_id, get_context().stream
            )
            if comm is None:
                return
            try:
                comm.handle_msg(
                    {
                        "content": {
                            "data": {
                                "method": "custom",
                                "content": request.content,
                            }
                        },
                        "buffers": request.buffers,
                    }
                )
            except Exception:
                LOGGER.exception(
                    "Widget message handler failed for %s", comm.comm_id
                )
            if self._kernel.state_updates:
                await self._kernel.propagate_ui_changes(set(), set())

    async def _handle_pdb_request(self, request: DebugCellCommand) -> None:
        await self._kernel.pdb_request(request.cell_id)

    async def _handle_rename(self, request: RenameNotebookCommand) -> None:
        with self._run_context():
            await self._kernel.rename_file(request.filename)

    async def _handle_receive_model_message(
        self, request: ModelCommand
    ) -> None:
        with self._run_context():
            ui_element_id, state = WIDGET_COMM_MANAGER.receive_comm_message(
                request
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
            elif self._kernel.state_updates:
                # Callbacks during message processing (e.g. widget observe
                # handlers) may have called mo.state setters. Process
                # those pending state updates now.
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
