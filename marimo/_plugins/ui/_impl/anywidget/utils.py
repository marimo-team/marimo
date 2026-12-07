# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from marimo._dependencies.dependencies import DependencyManager
from marimo._plugins.ui._impl.anywidget.types import (
    BufferPaths,
    WidgetModelState,
    WidgetModelStateWithoutBuffers,
)

PROTECTED_TRAITS = frozenset({"_css", "_esm"})


def is_writable_buffer_path(path: list[str | int]) -> bool:
    return bool(path) and path[0] not in PROTECTED_TRAITS


def extract_buffer_paths(
    message: WidgetModelState,
) -> tuple[WidgetModelStateWithoutBuffers, BufferPaths, list[bytes]]:
    """
    Extract buffer paths from a message.
    """
    DependencyManager.ipywidgets.require("for anywidget support.")
    import ipywidgets  # type: ignore

    _remove_buffers = ipywidgets.widgets.widget._remove_buffers  # type: ignore

    # Get the initial state of the widget
    state, buffer_paths, buffers = _remove_buffers(message)  # type: ignore

    return state, buffer_paths, buffers  # type: ignore
