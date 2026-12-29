# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import Annotated, Literal, NotRequired

from marimo._plugins.ui._contracts.model import (
    Default,
    Description,
    ModelContract,
)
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
        "label": Annotated[
            str | None,
            Description("Rendered HTML label. Null hides the label."),
        ],
        "start": Annotated[
            Numeric,
            Description(
                "Lowest position, inclusive. Zero for explicit steps."
            ),
        ],
        "stop": Annotated[
            Numeric,
            Description(
                "Highest position, inclusive. The last index for explicit steps."
            ),
        ],
        "step": NotRequired[
            Annotated[
                Numeric,
                Description(
                    "Increment between positions. The editor defaults to 1. Explicit steps use 1."
                ),
            ]
        ],
        "steps": Annotated[
            list[Numeric] | None,
            Description(
                "Numbers in slider order. An empty list or null selects a numeric range."
            ),
        ],
        "debounce": NotRequired[
            Annotated[
                _Flag,
                Description(
                    "Send the position when the drag ends. By default, send each change."
                ),
            ]
        ],
        "disabled": NotRequired[
            Annotated[
                bool,
                Description(
                    "Disable interaction and reject writes. Omit to allow changes."
                ),
            ]
        ],
        "orientation": NotRequired[
            Annotated[
                _Orientation,
                Description(
                    "Direction of the slider track. Defaults to horizontal."
                ),
            ]
        ],
        "show-value": NotRequired[
            Annotated[
                _Flag,
                Description(
                    "Show the selected number beside the slider. Hidden by default."
                ),
            ]
        ],
        "include-input": NotRequired[
            Annotated[
                _Flag,
                Description(
                    "Show a numeric input for the displayed number. Hidden by default."
                ),
            ]
        ],
        "full-width": NotRequired[
            Annotated[
                _Flag,
                Description(
                    "Stretch a horizontal slider to the container width. Defaults to false."
                ),
            ]
        ],
    },
)


SliderConfig.__doc__ = (
    "Bounds, display options and input behavior for the slider."
)


class SliderState(TypedDict):
    """The current position of the slider."""

    value: Annotated[
        Numeric,
        Description(
            "For explicit steps, send a zero-based index and display steps[value]. "
            "For a numeric range, send the selected number."
        ),
    ]


SLIDER_CONTRACT = ModelContract(
    id="marimo.ui.slider.v1",
    summary="Select a number from a range or a list of steps.",
    description=(
        "All views share the confirmed position. Each view can preview a drag locally. "
        "Writes must be finite and within the inclusive bounds. "
        "Integer sliders reject fractional positions."
    ),
    config=SliderConfig,
    state=SliderState,
)
