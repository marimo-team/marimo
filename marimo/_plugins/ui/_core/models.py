# Copyright 2026 Marimo. All rights reserved.
"""Kernel ownership of widget models in the native editor."""

from __future__ import annotations

import re
import weakref
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import msgspec

from marimo._core import protocol
from marimo._messaging.msgspec_encoder import encode_json_bytes
from marimo._messaging.notification import (
    ModelPatchedNotification,
    ModelPostedNotification,
    ModelPublishedNotification,
    ModelRemovedNotification,
    ModelWriteResultNotification,
)
from marimo._messaging.notification_utils import broadcast_notification
from marimo._runtime.context import get_context
from marimo._runtime.scratch import SCRATCH_CELL_ID

if TYPE_CHECKING:
    from collections.abc import Iterator

    from marimo._plugins.core.web_component import JSONType
    from marimo._plugins.ui._contracts.model import ModelContract
    from marimo._plugins.ui._core.ui_element import UIElement
    from marimo._runtime.commands import WriteModelCommand
    from marimo._runtime.functions import Function
    from marimo._types.ids import CellId_t

_MODEL_ID = re.compile(
    r"""data-model-id=(?:['"]|&(?:amp;)*(?:#x27;|#39;|quot;))([a-f0-9-]+)"""
)


@dataclass
class _Registration:
    element: weakref.ref[UIElement[Any, Any]]
    cell_id: CellId_t
    contract: ModelContract[Any, Any]
    config: dict[str, protocol.JsonValue]


def _children(
    element: UIElement[Any, Any], *, include_forms: bool
) -> tuple[UIElement[Any, Any], ...]:
    from marimo._plugins.ui._impl.chat.chat import chat
    from marimo._plugins.ui._impl.input import form

    if element._lens_children is not None:
        return tuple(element._lens_children.values())
    if include_forms and isinstance(element, chat):
        return element._reply_elements()
    if include_forms and isinstance(element, form):
        return (element.element,)
    return ()


def comm_updates(
    comm: object,
) -> list[tuple[UIElement[Any, Any], CellId_t, Any]]:
    """Refresh each wrapper before its parents, once per object."""
    from marimo._plugins.ui._impl.from_anywidget import anywidget

    registry = get_context().ui_element_registry
    updates: list[tuple[UIElement[Any, Any], CellId_t, Any]] = []
    affected: dict[int, bool] = {}

    def visit(element: UIElement[Any, Any]) -> bool:
        key = id(element)
        if key in affected:
            return affected[key]
        affected[key] = False
        if isinstance(element, anywidget):
            affected[key] = element.widget.comm is comm
        else:
            for child in _children(element, include_forms=False):
                if visit(child):
                    affected[key] = True
        if affected[key]:
            # An empty patch reads the current values without a second write.
            updates.append((element, registry.get_cell(element._id), {}))
        return affected[key]

    for _, element in registry.iter_bindings():
        visit(element)
    return updates


class WidgetModels:
    """Keep models live while a cell displays or binds their widgets."""

    def __init__(self) -> None:
        # A cached widget can reappear after its last view disappears.
        self._known: dict[protocol.ModelId, _Registration] = {}
        self._created: list[UIElement[Any, Any]] = []
        self._background: ContextVar[list[UIElement[Any, Any]]] = ContextVar(
            "widget_output"
        )
        self._live: dict[protocol.ModelId, UIElement[Any, Any]] = {}
        self._outputs: dict[CellId_t, set[protocol.ModelId]] = {}

    def register(
        self, element: UIElement[Any, Any], config: dict[str, JSONType]
    ) -> bool:
        if element._contract is None:
            return False
        cell_id = get_context().cell_id
        assert cell_id is not None
        # An f-string can drop the last Python reference before display.
        self._background.get(self._created).append(element)
        self._known[protocol.ModelId(element._random_id)] = _Registration(
            weakref.ref(element),
            cell_id,
            element._contract,
            msgspec.json.decode(encode_json_bytes(config)),
        )
        return True

    @contextmanager
    def background_output(self) -> Iterator[None]:
        """Keep temporary widgets alive across awaits while other commands finish."""
        created: list[UIElement[Any, Any]] = []
        token = self._background.set(created)
        try:
            yield
        finally:
            self._background.reset(token)
            created.clear()

    def display(self, cell_id: CellId_t, data: str) -> None:
        self.invalidate(cell_id)
        self.add_output(cell_id, data)

    def add_output(self, cell_id: CellId_t, data: str) -> None:
        for element in self.publish_output(data):
            self._outputs.setdefault(cell_id, set()).add(
                protocol.ModelId(element._random_id)
            )

    def publish_output(self, data: str) -> tuple[UIElement[Any, Any], ...]:
        """Publish embedded widgets and return them to the owner of this output."""
        if not self._known or "data-model-id" not in data:
            return ()
        elements = []
        for token in _MODEL_ID.findall(data):
            model_id = protocol.ModelId(token)
            if model_id in self._known:
                self._publish(model_id)
                if (element := self._live.get(model_id)) is not None:
                    elements.append(element)
        return tuple(elements)

    def _publish(self, model_id: protocol.ModelId) -> None:
        if model_id in self._live:
            return
        registration = self._known[model_id]
        element = registration.element()
        if element is None:
            return
        self._live[model_id] = element
        broadcast_notification(
            ModelPublishedNotification(
                model=protocol.Model(
                    id=model_id,
                    contract=registration.contract.id,
                    config=registration.config,
                    state={"value": element._value_frontend},
                ),
            )
        )

    def invalidate(self, cell_id: CellId_t) -> None:
        self._outputs.pop(cell_id, None)

    def finish(self) -> None:
        """Remove unused models after all cells in the command have run."""
        if not self._known:
            return
        self._created.clear()
        ctx = get_context()
        bound: set[int] = set()
        pending = [
            element for _, element in ctx.ui_element_registry.iter_bindings()
        ]
        visible = {
            model_id
            for cell_id, models in self._outputs.items()
            if cell_id == SCRATCH_CELL_ID
            or (
                (cell := ctx.graph.cells.get(cell_id)) is not None
                and not cell.stale
            )
            for model_id in models
        }
        for model_id in visible:
            if (shown := self._live.get(model_id)) is not None:
                pending.append(shown)
        while pending:
            owner = pending.pop()
            if id(owner) not in bound:
                bound.add(id(owner))
                pending.extend(_children(owner, include_forms=True))
        for model_id, registration in list(self._known.items()):
            element = registration.element()
            if element is None:
                del self._known[model_id]
            elif id(element) in bound or model_id in visible:
                self._publish(model_id)
            elif self._live.pop(model_id, None) is not None:
                element._on_model_removed()
                broadcast_notification(
                    ModelRemovedNotification(model_id=model_id)
                )

    def resolve_call(
        self, model_id: protocol.ModelId, name: str
    ) -> Function[Any, Any] | None:
        element = self._live.get(model_id)
        if element is None:
            return None
        registration = self._known[model_id]
        if name not in registration.contract.rpcs:
            return None
        return registration.contract.bind(
            element, name, cell_id=registration.cell_id
        )

    def live_element(
        self, model_id: protocol.ModelId
    ) -> UIElement[Any, Any] | None:
        return self._live.get(model_id)

    def live_target(
        self, model_id: protocol.ModelId
    ) -> tuple[UIElement[Any, Any], CellId_t] | None:
        if (element := self.live_element(model_id)) is None:
            return None
        return element, self._known[model_id].cell_id

    def post(
        self, element: UIElement[Any, Any], content: protocol.JsonValue
    ) -> None:
        model_id = protocol.ModelId(element._random_id)
        if self._live.get(model_id) is not element:
            return
        broadcast_notification(
            ModelPostedNotification(
                message=protocol.ModelPost(id=model_id, content=content)
            )
        )

    def resolve(
        self, write: WriteModelCommand
    ) -> tuple[UIElement[Any, Any], CellId_t, protocol.JsonValue]:
        element = self._live.get(write.model_id)
        if element is None or element._is_clone:
            raise ValueError("This model does not accept writes")
        registration = self._known[write.model_id]
        if registration.config.get("disabled"):
            raise ValueError(f"The {element.__class__.__name__} is disabled")
        if write.state.keys() != {"value"}:
            raise ValueError("Expected only the widget value")
        state = msgspec.convert(write.state, type=registration.contract.state)
        element._validate_model_value(state["value"])
        return element, registration.cell_id, state["value"]

    def report_value(
        self,
        element: UIElement[Any, Any],
        write_id: str | None,
        *,
        error: str | None = None,
    ) -> None:
        model_id = protocol.ModelId(element._random_id)
        widget = self._live.get(model_id)
        if widget is None:
            return
        state: dict[str, protocol.JsonValue] = {
            "value": widget._value_frontend
        }
        if write_id is None or error is not None:
            broadcast_notification(
                ModelPatchedNotification(
                    patch=protocol.ModelPatch(id=model_id, state=state),
                )
            )
        if write_id is not None:
            broadcast_notification(
                ModelWriteResultNotification(
                    write_id=write_id,
                    result=error if error is not None else state,
                )
            )
