# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from threading import local
from typing import TYPE_CHECKING, Any

from marimo._core.models import same_json_value
from marimo._loggers import marimo_logger
from marimo._messaging.notification import (
    EsmSpec,
    ModelClose,
    ModelCustom,
    ModelLifecycleNotification,
    ModelMessage,
    ModelOpen,
    ModelUpdate,
    ModelWriteResultNotification,
)
from marimo._messaging.notification_utils import broadcast_notification
from marimo._runtime.commands import (
    ModelCommand,
    ModelUpdateMessage,
)
from marimo._types.ids import WidgetModelId
from marimo._utils.code import hash_code

if TYPE_CHECKING:
    import ipywidgets  # type: ignore

    from marimo._messaging.types import Stream
    from marimo._runtime.commands import WriteModelCommand
    from marimo._runtime.context.utils import RunMode

LOGGER = marimo_logger()


@dataclass
class MarimoCommManager:
    comms: dict[WidgetModelId, MarimoComm] = field(default_factory=dict)

    def register_comm(self, comm: MarimoComm) -> str:
        comm_id = comm.comm_id
        self.comms[comm_id] = comm
        return comm_id

    def unregister_comm(self, comm: MarimoComm) -> MarimoComm:
        return self.comms.pop(comm.comm_id)

    def get_live_comm(
        self, model_id: str, stream: Stream
    ) -> MarimoComm | None:
        comm = self.comms.get(WidgetModelId(model_id))
        if comm is None or not comm.is_live_for(stream):
            return None
        return comm

    def receive_comm_message(
        self,
        command: ModelCommand,
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Receive a message from the frontend and forward to the comm.

        Returns:
            A tuple of (ui_element_id, state) if this is an "update" message
            and there's a ui_element_id, otherwise (None, None).
            The caller can use this to trigger a cell re-run.
        """
        if command.model_id not in self.comms:
            # Expected race: the frontend may send messages to a comm
            # that was already closed (cell re-run, server shutdown).
            LOGGER.debug(
                "Received message for unknown comm: %s", command.model_id
            )
            return (None, None)

        comm = self.comms[command.model_id]

        # Clients may write widget state, never code or style: anything
        # surviving this reaches `widget.set_state` and is echoed to
        # peers. Filter by known-key list; other underscore traits are
        # legitimate widget state.
        message = command.message
        if isinstance(message, ModelUpdateMessage):
            for key in ("_esm", "_css"):
                message.state.pop(key, None)

        comm.handle_msg(command.into_comm_payload())

        # For update messages, return ui_element_id and state for cell re-run
        if isinstance(message, ModelUpdateMessage) and comm.ui_element_id:
            return (comm.ui_element_id, message.state)

        return (None, None)


Msg = dict[str, Any]
MsgCallback = Callable[[Msg], None]
DataType = dict[str, Any] | None
MetadataType = dict[str, Any] | None
Buffer = bytes | memoryview | bytearray
BufferType = list[Buffer] | None


def _ensure_bytes(buf: object) -> bytes:
    """Coerce a buffer to plain `bytes` for msgspec serialization.

    msgspec natively handles `bytes`, `memoryview`, and `bytearray`.
    Some libraries (e.g. obstore) use custom types that hold binary data
    but aren't subclasses of these, so msgspec can't serialize them directly.

    `bytes()` handles memoryview/bytearray on all Python versions, and
    on Python 3.12+ also handles any object implementing `__buffer__`.
    """
    if isinstance(buf, bytes):
        return buf
    return bytes(buf)  # type: ignore[call-overload,no-any-return]


def _create_model_message(
    data: dict[str, Any],
    buffers: list[Buffer],
    esm_spec: EsmSpec | None = None,
) -> ModelMessage | None:
    """Create the appropriate ModelMessage based on the method field.

    Returns None for methods that should be skipped, including
    `echo_update`. `data` is the ipywidgets-shaped comm payload;
    `esm_spec` is minted by the comm itself, never supplied by comm
    callers.
    """
    bbuffers = [_ensure_bytes(b) for b in buffers]
    method = data.get("method", "update")
    state = data.get("state", {})
    buffer_paths = data.get("buffer_paths", [])

    if method == "open":
        return ModelOpen(
            state=state,
            buffer_paths=buffer_paths,
            buffers=bbuffers,
            esm_spec=esm_spec,
        )
    elif method == "update":
        return ModelUpdate(
            state=state,
            buffer_paths=buffer_paths,
            buffers=bbuffers,
            esm_spec=esm_spec,
        )
    elif method == "custom":
        return ModelCustom(
            content=data.get("content"),
            buffers=bbuffers,
        )
    elif method == "echo_update":
        # ipywidgets' acknowledgement of a client write. Broadcasting
        # it would feed the write back into the sender's model,
        # re-firing change listeners. Reconnect replay records client
        # writes server-side instead (SessionView.add_control_request).
        return None
    else:
        LOGGER.warning("Unknown method: %s, skipping", method)
        return None


class TraitReadbackError(ValueError):
    """The widget can no longer report its state."""


class _WriteContext(local):
    """A file watcher can send independent updates on a background thread."""

    keys: set[str] | None = None
    observers: list[ModelUpdate] | None = None
    readback: list[ModelUpdate] | None = None


def _select_traits(
    message: ModelUpdate, keys: set[str], *, include: bool
) -> ModelUpdate:
    state = {k: v for k, v in message.state.items() if (k in keys) == include}
    paths: list[list[str | int]] = []
    buffers: list[bytes] = []
    for path, buf in zip(message.buffer_paths, message.buffers, strict=True):
        if (path[0] in keys) == include:
            paths.append(path)
            buffers.append(buf)
    return ModelUpdate(
        state=state,
        buffer_paths=paths,
        buffers=buffers,
        esm_spec=message.esm_spec,
    )


def _trait_buffers(
    update: ModelOpen | ModelUpdate,
) -> dict[tuple[str | int, ...], bytes]:
    return {
        tuple(path): data
        for path, data in zip(update.buffer_paths, update.buffers, strict=True)
    }


# Compare to `ipykernel.comm.Comm`
#  (uses the marimo context instead of a Kernel to send/receive messages).
# Also note that `ipywidgets.widgets.Widget` is responsible to
#  calling these methods when need be.
class MarimoComm:
    # `ipywidgets.widgets.Widget` does some checks for
    # `if self.comm.kernel is not None`
    kernel = "marimo"

    def __init__(
        self,
        comm_id: WidgetModelId,
        comm_manager: MarimoCommManager,
        target_name: str,
        data: DataType = None,
        metadata: MetadataType = None,
        buffers: BufferType = None,
        widget: ipywidgets.Widget | None = None,
        **keys: object,
    ) -> None:
        del keys  # unused
        del metadata  # unused
        self._msg_callback: MsgCallback | None = None
        self._close_callback: MsgCallback | None = None
        self._closed: bool = False
        self._closed_data: dict[str, object] = {}
        self._widget = widget
        self._marimo_view: object | None = None
        self._write = _WriteContext()
        self._sent: dict[str, Any] = {}
        self._sent_buffers: dict[tuple[str | int, ...], bytes] = {}

        self.comm_id = comm_id
        self.comm_manager = comm_manager
        self.target_name = target_name
        self.ui_element_id: str | None = None

        # Library-owned callbacks (such as anywidget's file watcher) may send
        # from a plain background thread, which has no marimo runtime context.
        # Bind the comm to the session in which it was opened so those sends
        # retain both their transport and edit/run policy.
        from marimo._runtime.context import safe_get_context
        from marimo._runtime.context.utils import get_mode

        ctx = safe_get_context()
        self._track_traits = (
            ctx is not None and ctx.ui_element_registry.models is not None
        )
        self._stream: Stream | None = ctx.stream if ctx is not None else None
        self._mode: RunMode | None = get_mode()
        self._open(data=data, buffers=buffers)

    def is_live_for(self, stream: Stream) -> bool:
        return not self._closed and self._stream is stream

    def _open(
        self,
        data: DataType = None,
        buffers: BufferType = None,
    ) -> None:
        """Open the comm and send initial state.

        Mints the widget's ESM spec, kept on the comm so repr
        formatters can reference this model without re-minting.
        Traditional ipywidgets have no `_esm` and get no spec.
        """
        LOGGER.debug("Opening comm %s", self.comm_id)
        data = dict(data or {})
        state = data.get("state", {})
        esm = state.get("_esm")
        self.esm_spec: EsmSpec | None = (
            EsmSpec.from_esm(esm) if isinstance(esm, str) and esm else None
        )
        if self.esm_spec is not None:
            # Code travels only via the spec (see EsmSpec); copy the
            # state dict since callers may still own it.
            data["state"] = {k: v for k, v in state.items() if k != "_esm"}
        self.comm_manager.register_comm(self)
        try:
            self._broadcast(data, buffers or [], esm_spec=self.esm_spec)
            self._closed = False
        except Exception:
            self.comm_manager.unregister_comm(self)
            raise

    # Legacy method for ipywidgets compatibility
    def open(
        self,
        data: DataType = None,
        metadata: MetadataType = None,
        buffers: BufferType = None,
        **keys: object,
    ) -> None:
        del metadata, keys  # unused
        self._open(data=data, buffers=buffers)

    def send(
        self,
        data: DataType = None,
        metadata: MetadataType = None,
        buffers: BufferType = None,
    ) -> None:
        """Send a message to the frontend (state update or custom message).

        An `_esm` change (e.g. anywidget's file watcher) becomes a
        fresh spec on the update in edit sessions (hot reload) and is
        dropped everywhere else, so a viewer's widget code is immutable.
        """
        del metadata  # unused
        LOGGER.debug("Sending comm message %s", self.comm_id)
        data = dict(data or {})
        state = data.get("state")
        if self._write.readback is not None:
            message = _create_model_message(data, buffers or [])
            if isinstance(message, ModelUpdate):
                self._write.readback.append(message)
                return
        changed_spec: EsmSpec | None = None
        if isinstance(state, dict) and "_esm" in state:
            esm = state["_esm"]
            data["state"] = {k: v for k, v in state.items() if k != "_esm"}
            if (
                self._mode == "edit"
                and isinstance(esm, str)
                and esm
                and (
                    self.esm_spec is None
                    or hash_code(esm) != self.esm_spec.hash
                )
            ):
                self.esm_spec = EsmSpec.from_esm(esm)
                changed_spec = self.esm_spec
        self._broadcast(data, buffers or [], esm_spec=changed_spec)

    def _snapshot(self, state: dict[str, Any]) -> dict[str, Any]:
        if self._widget is None:
            return deepcopy(state)
        # Some widgets expose raw child instances in synced containers.
        # Copy their references in the same format as ipywidgets.
        import ipywidgets  # type: ignore

        snapshot: dict[str, Any] = ipywidgets.widget_serialization["to_json"](
            state, self._widget
        )
        return snapshot

    def _read_traits(self, keys: set[str]) -> ModelUpdate:
        if self._widget is not None and not keys.issubset(self._widget.keys):
            raise ValueError("Unknown widget trait")
        captured: list[ModelUpdate] = []
        self._write.readback = captured
        try:
            if self._widget is not None:
                self._widget.send_state(key=keys)
            else:
                # Descriptor widgets only support whole-state requests.
                self.handle_msg(
                    {
                        "content": {"data": {"method": "request_state"}},
                        "buffers": [],
                    }
                )
            if len(captured) != 1:
                raise ValueError("Widget cannot confirm trait updates")
            update = _select_traits(captured[0], keys, include=True)
            update.state = self._snapshot(update.state)
        except Exception as exc:
            raise TraitReadbackError(str(exc) or type(exc).__name__) from exc
        finally:
            self._write.readback = None
        if set(update.state).union(p[0] for p in update.buffer_paths) != keys:
            raise ValueError("Unknown widget trait")
        return update

    def write_traits(
        self, request: WriteModelCommand
    ) -> tuple[ModelWriteResultNotification, bool]:
        """Return the confirmed traits or error, and whether state changed."""
        keys = set(request.state)
        for path in request.buffer_paths:
            if not path or not isinstance(path[0], str):
                raise ValueError("Invalid widget buffer path")
            keys.add(path[0])
        if self._msg_callback is None or not keys or keys & {"_esm", "_css"}:
            raise ValueError("Widget does not accept this write")

        before = self._read_traits(keys)
        error = None
        # Both handlers insert bytes into the state in place.
        state = deepcopy(request.state) if request.buffers else request.state
        self._write.keys = keys
        observers: list[ModelUpdate] = []
        self._write.observers = observers
        try:
            if self._widget is not None:
                # ipywidgets' _handle_msg catches trait validation errors.
                from ipywidgets.widgets.widget import _put_buffers  # type: ignore

                _put_buffers(state, request.buffer_paths, request.buffers)
                self._widget.set_state(state)
            else:
                self.handle_msg(
                    {
                        "content": {
                            "data": {
                                "method": "update",
                                "state": state,
                                "buffer_paths": request.buffer_paths,
                            }
                        },
                        "buffers": request.buffers,
                    }
                )
        except Exception as exc:
            # A setter or observer can raise after committing some traits.
            error = str(exc) or type(exc).__name__
        finally:
            self._write.keys = None
            self._write.observers = None

        try:
            confirmed = self._read_traits(keys)
        except Exception as exc:
            for update in observers:
                self._publish(update)
            raise TraitReadbackError(
                error or str(exc) or type(exc).__name__
            ) from exc

        requested_changed = not same_json_value(
            before.state, confirmed.state
        ) or _trait_buffers(before) != _trait_buffers(confirmed)
        # A failed setter can still publish changes, independently of the write.
        updates = [update for update in observers if self._remember(update)]
        changed = requested_changed or bool(updates)
        self._remember(confirmed)
        if error is not None:
            for update in updates:
                self._publish(update)
            if requested_changed:
                self._publish(confirmed)
            return ModelWriteResultNotification(
                write_id=request.write_id, result=error
            ), changed
        return ModelWriteResultNotification(
            write_id=request.write_id,
            comm_id=self.comm_id,
            result=confirmed.state,
            buffers=confirmed.buffers,
            buffer_paths=confirmed.buffer_paths,
            observer_updates=updates,
        ), changed

    def close(
        self,
        data: DataType = None,
        metadata: MetadataType = None,
        buffers: BufferType = None,
        deleting: bool = False,
    ) -> None:
        """Close the comm."""
        del data, metadata, buffers  # unused for close
        LOGGER.debug("Closing comm %s", self.comm_id)
        if self._closed:
            return
        self._closed = True
        self._marimo_view = None
        self._sent.clear()
        self._sent_buffers.clear()

        self._publish(ModelClose())

        if not deleting:
            self.comm_manager.unregister_comm(self)

    def __del__(self) -> None:
        self.close(deleting=True)

    def _broadcast(
        self,
        data: dict[str, Any],
        buffers: list[Buffer],
        esm_spec: EsmSpec | None = None,
    ) -> None:
        """Broadcast a model lifecycle notification."""
        message = _create_model_message(data, buffers, esm_spec=esm_spec)
        if message is None:
            return
        if isinstance(message, ModelUpdate) and self._write.keys is not None:
            # The host publishes the requested fields with their request ID.
            # Keep changes to other traits made by observers.
            message = _select_traits(message, self._write.keys, include=False)
            if not (message.state or message.buffers or message.esm_spec):
                return
            if message.esm_spec is None:
                assert self._write.observers is not None
                message.state = self._snapshot(message.state)
                self._write.observers.append(message)
                return
        if (
            isinstance(message, (ModelOpen, ModelUpdate))
            and self._track_traits
        ):
            message.state = self._snapshot(message.state)
            self._remember(message)
        self._publish(message)

    def _remember(self, update: ModelOpen | ModelUpdate) -> bool:
        """Compare only touched traits, including bytes without a JSON key."""
        incoming = _trait_buffers(update)
        keys = set(update.state)
        keys.update(
            path[0] for path in incoming if path and isinstance(path[0], str)
        )
        previous = {
            path: data
            for path, data in self._sent_buffers.items()
            if path[0] in keys
        }
        changed = previous != incoming or not same_json_value(
            {key: self._sent[key] for key in keys if key in self._sent},
            update.state,
        )
        if changed:
            for key in keys - update.state.keys():
                self._sent.pop(key, None)
            self._sent.update(update.state)
            for path in previous:
                del self._sent_buffers[path]
            self._sent_buffers.update(incoming)
        return changed

    def _publish(self, message: ModelMessage) -> None:
        broadcast_notification(
            ModelLifecycleNotification(
                model_id=self.comm_id,
                message=message,
            ),
            stream=self._stream,
        )

    # This is the method that ipywidgets.widgets.Widget uses to respond to
    # client-side changes
    def on_msg(self, callback: MsgCallback) -> None:
        self._msg_callback = callback

    def on_close(self, callback: MsgCallback) -> None:
        self._close_callback = callback

    def handle_msg(self, msg: Msg) -> None:
        LOGGER.debug("Handling message for comm %s", self.comm_id)
        if self._msg_callback is not None:
            self._msg_callback(msg)
        else:
            LOGGER.warning(
                "Received message for comm %s but no callback registered",
                self.comm_id,
            )

    def handle_close(self, msg: Msg) -> None:
        if self._close_callback is not None:
            self._close_callback(msg)
        else:
            LOGGER.debug(
                "Received close for comm %s but no callback registered",
                self.comm_id,
            )
