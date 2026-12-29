# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import json
import re
from html import escape, unescape
from typing import (
    TYPE_CHECKING,
    Any,
    TypeVar,
    cast,
)

from marimo._messaging.msgspec_encoder import encode_json_str
from marimo._output.md import _md
from marimo._output.mime import MIME

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from typing import TypeAlias

    JSONType: TypeAlias = (
        Mapping[str, "JSONType"]
        | Sequence["JSONType"]
        | str
        | int
        | float
        | bool
        | object
        | MIME
        | None
    )

else:
    JSONType = Any

S = TypeVar("S", bound=JSONType)


def _build_attr(name: str, value: JSONType) -> str:
    encoded = encode_json_str(value)
    # Encode `<` and `>` as JSON `\uXXXX` escapes so the parsed attribute
    # value (post HTML unescaping) contains no literal `<` or `>`.
    # DOMPurify's SAFE_FOR_XML rule strips any attribute whose value matches
    # `]>` (or `</style>` etc.); without this, cell strings like `]>` or
    # `]>>` (atom-mapped reaction SMILES) would silently drop plugin args.
    # `JSON.parse` decodes `<`/`>` natively, so the frontend sees
    # the original characters.
    encoded = encoded.replace(">", "\\u003e").replace("<", "\\u003c")
    processed = escape(encoded)
    # manual escapes for things html.escape doesn't escape
    #
    # - backslashes, when unescaped can lead to problems
    # when embedding in markdown
    # - dollar sign, when unescaped can incorrectly be recognized as
    # latex delimiter when embedding into markdown
    # - brackets can be interpreted as markdown links or images
    processed = (
        processed.replace("\\", "&#92;")
        .replace("$", "&#36;")
        .replace("[", "&#91;")
        .replace("]", "&#93;")
    )
    return f"data-{name}='{processed}'"


def build_ui_plugin(
    component_name: str,
    initial_value: JSONType | None,
    label: str | None,
    args: dict[str, JSONType],
    slotted_html: str = "",
) -> str:
    """
    Build HTML for a UI (stateful) plugin.

    Args:
    ----
    component_name: tag name of the component
    initial_value: JSON-serializable initial value of the component
    label: markdown string that component may use a text label
    args: mapping from arg names to JSON-serializable value
    slotted_html: HTML to slot in the component

    Returns:
    -------
    HTML text for the component
    """
    config = ui_plugin_config(label, args)
    return render_ui_plugin(
        component_name, initial_value, config, slotted_html
    )


def ui_plugin_config(
    label: str | None, args: dict[str, JSONType]
) -> dict[str, JSONType]:
    """Normalize the label and arguments once for HTML and model records."""
    if "initial-value" in args:
        raise ValueError("initial-value is a reserved argument.")
    if "label" in args:
        raise ValueError("label is a reserved argument.")

    return {
        "label": _md(label).text if label else None,
        **{name: value for name, value in args.items() if value is not None},
    }


def render_ui_plugin(
    component_name: str,
    initial_value: JSONType | None,
    config: dict[str, JSONType],
    slotted_html: str,
) -> str:
    return build_stateless_plugin(
        component_name,
        {"initial-value": initial_value, **config},
        slotted_html,
    )


def build_stateless_plugin(
    component_name: str,
    args: dict[str, JSONType],
    slotted_html: str = "",
) -> str:
    """
    Build HTML for a stateless plugin.

    Args:
    ----
    component_name: tag name of the component
    args: mapping from arg names to JSON-serializable value
    slotted_html: HTML to slot in the component

    Returns:
    -------
    HTML text for the component
    """
    attrs = [_build_attr(name, value) for name, value in args.items()]
    return (
        f"<{component_name} {' '.join(attrs)}>"
        f"{slotted_html}"
        f"</{component_name}>"
    )


def parse_initial_value(text: str) -> JSONType:
    """Get initial value from HTML for a UI element."""
    match = re.search("data-initial-value='(.*?)'", text)
    if match is None:
        raise ValueError("Invalid component HTML: ", text)
    return cast(JSONType, json.loads(unescape(match.groups()[0])))
