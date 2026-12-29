# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from marimo._core.protocol import JsonValue
from marimo._plugins.ui._contracts.model import Description, ModelContract
from marimo._utils.typing import TypedDict

if TYPE_CHECKING:
    from pydantic import GetCoreSchemaHandler
    from pydantic_core import CoreSchema


class AnyWidgetEsmSpec(TypedDict):
    """Kernel-provided module for a widget view."""

    url: Annotated[
        str, Description("URL from which the view imports the module.")
    ]
    hash: Annotated[
        str, Description("Source hash used to detect code changes.")
    ]


class AnyWidgetConfig(TypedDict):
    """Module metadata shared by all views of a comm."""

    esm_spec: Annotated[
        AnyWidgetEsmSpec | None,
        Description(
            "Module to render, or null for a model without its own ESM."
        ),
    ]


class _Json:
    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: object, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return {"type": "any", "ref": "AnyWidgetJsonValue"}


AnyWidgetState = dict[str, Annotated[JsonValue, _Json]]

ANYWIDGET_CONTRACT = ModelContract(
    id="anywidget.v1",
    config=AnyWidgetConfig,
    state=AnyWidgetState,
    messages=_Json,
    summary="Synchronized traits of one widget comm.",
    description=(
        "The widget defines its trait names. All views and marimo wrappers "
        "share the comm ID. Each child comm has its own model. Custom messages "
        "carry JSON and optional binary buffers to live listeners only."
    ),
)
