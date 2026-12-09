# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING, cast
from uuid import uuid4

if TYPE_CHECKING:
    import ipywidgets  # type: ignore

    from marimo._runtime.commands import ModelUpdateMessage
    from marimo._runtime.context.types import RuntimeContext

from marimo._dependencies.dependencies import DependencyManager
from marimo._plugins.ui._impl.comm import (  # pyright: ignore[reportMissingTypeStubs]
    BufferType,
    MarimoComm,
    MarimoCommManager,
)
from marimo._runtime.cell_lifecycle_item import CellLifecycleItem
from marimo._runtime.cell_lifecycle_registry import NoOwningCellError
from marimo._runtime.context import ContextNotInitializedError, get_context


class CommLifecycleItem(CellLifecycleItem):
    def __init__(self, comm: MarimoComm) -> None:
        self._comm = comm

    def create(self, context: RuntimeContext) -> None:
        del context

    def dispose(self, context: RuntimeContext, deletion: bool) -> bool:
        del context, deletion
        self._comm.close()
        return True


# Initialize ipywidgets using a MarimoComm
def init_marimo_widget(w: ipywidgets.Widget) -> None:
    DependencyManager.ipywidgets.require("for anywidget support.")
    import ipywidgets  # type: ignore

    __protocol_version__ = ipywidgets._version.__protocol_version__
    from marimo._plugins.ui._impl.anywidget.utils import extract_buffer_paths

    # Get the initial state of the widget
    state, buffer_paths, buffers = extract_buffer_paths(w.get_state())

    # Generate a random model_id so we can assign the same id to the comm
    if getattr(w, "_model_id", None) is None:
        w._model_id = uuid4().hex

    def write_traits(
        message: ModelUpdateMessage, buffers: list[bytes]
    ) -> None:
        from ipywidgets.widgets.widget import _put_buffers  # type: ignore
        from traitlets import TraitError

        _put_buffers(message.state, message.buffer_paths, buffers)
        # Widget._handle_msg logs validation errors. The host needs them
        # to fail the request. TraitError also rolls back earlier traits.
        with w.hold_trait_notifications():
            try:
                w.set_state(message.state)
            except Exception as exc:
                raise TraitError(str(exc)) from exc
        w.send_state(key=list(message.state))

    # Initialize the comm...this will also send the initial state of the widget
    w.comm = MarimoComm(
        comm_id=w._model_id,  # pyright: ignore
        comm_manager=WIDGET_COMM_MANAGER,
        target_name="jupyter.widgets",
        write_traits=write_traits,
        data={"state": state, "buffer_paths": buffer_paths, "method": "open"},
        buffers=cast(BufferType, buffers),
        metadata={"version": __protocol_version__},
    )

    # Register ipywidgets' message handler so it can process incoming messages
    # with proper buffer handling via _put_buffers and serializer support
    w.comm.on_msg(w._handle_msg)

    # Register lifecycle item so the comm is closed when the cell is
    # re-executed or deleted (sends ModelClose to the frontend).
    try:
        ctx = get_context()
    except ContextNotInitializedError:
        return
    try:
        ctx.cell_lifecycle_registry.add(CommLifecycleItem(w.comm))
    except NoOwningCellError:
        # The comm is already open. Closing the whole widget also drops it
        # from ipywidgets' instance registry.
        w.close()
        raise


WIDGET_COMM_MANAGER = MarimoCommManager()
