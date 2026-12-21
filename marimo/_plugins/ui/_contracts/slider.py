# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import Annotated, Literal, NotRequired

from marimo._plugins.ui._contracts.model import Default, ModelContract
from marimo._utils.typing import TypedDict

Numeric = int | float
_Flag = Annotated[bool, Default(False)]
_Orientation = Annotated[
    Literal["horizontal", "vertical"],
    Default("horizontal"),
]

SliderConfig = TypedDict(
    "SliderConfig",
    {
        "label": str | None,
        "start": Numeric,
        "stop": Numeric,
        "step": NotRequired[Numeric],
        "steps": list[Numeric] | None,
        "debounce": NotRequired[_Flag],
        "disabled": NotRequired[bool],
        "orientation": NotRequired[_Orientation],
        "show-value": NotRequired[_Flag],
        "include-input": NotRequired[_Flag],
        "full-width": NotRequired[_Flag],
    },
)


class SliderState(TypedDict):
    """With explicit steps, value is the index of the selected item."""

    value: Numeric


SLIDER_CONTRACT = ModelContract(
    id="marimo.ui.slider.v1",
    config=SliderConfig,
    state=SliderState,
)
