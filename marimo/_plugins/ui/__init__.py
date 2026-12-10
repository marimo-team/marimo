# Copyright 2026 Marimo. All rights reserved.
"""Interactive UI elements.

This module contains a library of interactive UI elements.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

__all__ = [
    "altair_chart",
    "anywidget",
    "array",
    "batch",
    "button",
    "chat",
    "checkbox",
    "code_editor",
    "data_editor",
    "data_explorer",
    "dataframe",
    "date",
    "date_range",
    "datetime",
    "dictionary",
    "dropdown",
    "experimental_data_editor",
    "file",
    "file_browser",
    "form",
    "matplotlib",
    "matrix",
    "microphone",
    "multiselect",
    "number",
    "panel",
    "plotly",
    "radio",
    "range_slider",
    "refresh",
    "run_button",
    "slider",
    "switch",
    "table",
    "tabs",
    "text",
    "text_area",
]

_MODULES = {
    "anywidget": "from_anywidget",
    "button": "input",
    "chat": "chat.chat",
    "checkbox": "input",
    "code_editor": "input",
    "dataframe": "dataframes.dataframe",
    "date": "dates",
    "date_range": "dates",
    "datetime": "dates",
    "dropdown": "input",
    "experimental_data_editor": "data_editor",
    "file": "input",
    "form": "input",
    "matplotlib": "mpl",
    "multiselect": "input",
    "number": "input",
    "panel": "from_panel",
    "radio": "input",
    "range_slider": "input",
    "slider": "input",
    "text": "input",
    "text_area": "input",
}


if TYPE_CHECKING:
    from marimo._plugins.ui._impl.altair_chart import altair_chart
    from marimo._plugins.ui._impl.array import array
    from marimo._plugins.ui._impl.batch import batch
    from marimo._plugins.ui._impl.chat.chat import chat
    from marimo._plugins.ui._impl.data_editor import (
        data_editor,
        experimental_data_editor,
    )
    from marimo._plugins.ui._impl.data_explorer import data_explorer
    from marimo._plugins.ui._impl.dataframes.dataframe import dataframe
    from marimo._plugins.ui._impl.dates import (
        date,
        date_range,
        datetime,
    )
    from marimo._plugins.ui._impl.dictionary import dictionary
    from marimo._plugins.ui._impl.file_browser import file_browser
    from marimo._plugins.ui._impl.from_anywidget import anywidget
    from marimo._plugins.ui._impl.from_panel import panel
    from marimo._plugins.ui._impl.input import (
        button,
        checkbox,
        code_editor,
        dropdown,
        file,
        form,
        multiselect,
        number,
        radio,
        range_slider,
        slider,
        text,
        text_area,
    )
    from marimo._plugins.ui._impl.matrix import matrix
    from marimo._plugins.ui._impl.microphone import microphone
    from marimo._plugins.ui._impl.mpl import matplotlib
    from marimo._plugins.ui._impl.plotly import plotly
    from marimo._plugins.ui._impl.refresh import refresh
    from marimo._plugins.ui._impl.run_button import run_button
    from marimo._plugins.ui._impl.switch import switch
    from marimo._plugins.ui._impl.table import table
    from marimo._plugins.ui._impl.tabs import tabs
else:

    def __getattr__(name: str) -> Any:
        if name not in __all__:
            raise AttributeError(
                f"module {__name__!r} has no attribute {name!r}"
            )
        module = import_module(f"{__name__}._impl.{_MODULES.get(name, name)}")
        value = getattr(module, name)
        globals()[name] = value
        return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
