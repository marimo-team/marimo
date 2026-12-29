# Copyright 2026 Marimo. All rights reserved.
"""Print one self-contained JSON Schema bundle per widget."""

from __future__ import annotations

import json
import sys
from typing import Any

from pydantic import TypeAdapter

from marimo._plugins.ui._contracts.anywidget import ANYWIDGET_CONTRACT
from marimo._plugins.ui._contracts.chat import CHAT_CONTRACT
from marimo._plugins.ui._contracts.model import RPC, ModelContract
from marimo._plugins.ui._contracts.slider import SLIDER_CONTRACT
from marimo._plugins.ui._contracts.table import TABLE_CONTRACT

CONTRACTS: dict[str, ModelContract[Any, Any]] = {
    "AnyWidget": ANYWIDGET_CONTRACT,
    "Chat": CHAT_CONTRACT,
    "Slider": SLIDER_CONTRACT,
    "Table": TABLE_CONTRACT,
}


def _docs(source: ModelContract[Any, Any] | RPC) -> dict[str, str]:
    docs = {}
    if source.summary:
        docs["summary"] = source.summary
    if source.description:
        docs["description"] = source.description
    return docs


def generate() -> dict[str, Any]:
    widgets = {}
    for name, contract in CONTRACTS.items():
        types: dict[str, Any] = {
            "config": contract.config,
            "state": contract.state,
        }
        if contract.messages is not None:
            types["messages"] = contract.messages
        for method, rpc in contract.rpcs.items():
            types[f"{method}.args"] = rpc.args
            types[f"{method}.result"] = rpc.result
        refs, schema = TypeAdapter.json_schemas(
            [
                (key, "validation", TypeAdapter(cls))
                for key, cls in types.items()
            ]
        )
        schemas = {key: ref for (key, _), ref in refs.items()}
        for key, suffix in (("state", "State"), ("messages", "Event")):
            if key in schemas and "$ref" not in schemas[key]:
                definition = f"{name}{suffix}"
                schema["$defs"][definition] = schemas[key]
                schemas[key] = {"$ref": f"#/$defs/{definition}"}
        widgets[name] = {
            "id": contract.id,
            **_docs(contract),
            "config": schemas["config"],
            "state": schemas["state"],
            **(
                {"messages": schemas["messages"]}
                if "messages" in schemas
                else {}
            ),
            "rpcs": {
                method: {
                    **_docs(rpc),
                    "args": schemas[f"{method}.args"],
                    "result": schemas[f"{method}.result"],
                }
                for method, rpc in contract.rpcs.items()
            },
            "$defs": schema["$defs"],
        }
    return widgets


if __name__ == "__main__":
    json.dump(generate(), sys.stdout, indent=2)
    sys.stdout.write("\n")
