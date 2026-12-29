# Copyright 2026 Marimo. All rights reserved.
"""Print one self-contained JSON Schema bundle per widget."""

from __future__ import annotations

import json
import re
import sys
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter

from marimo._plugins.ui._contracts.anywidget import ANYWIDGET_CONTRACT
from marimo._plugins.ui._contracts.chat import CHAT_CONTRACT
from marimo._plugins.ui._contracts.model import RPC, ModelContract
from marimo._plugins.ui._contracts.slider import SLIDER_CONTRACT
from marimo._plugins.ui._contracts.table import TABLE_CONTRACT

if TYPE_CHECKING:
    from pydantic.json_schema import JsonSchemaValue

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


def _schema_name(name: str, key: str) -> str:
    if key == "messages":
        return f"{name}Event"
    return name + "".join(
        part[0].upper() + part[1:] for part in re.findall(r"[a-zA-Z0-9]+", key)
    )


def _identifier(name: str) -> str:
    # Orval folds separators and changes casing when naming exports.
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _close_rpc_records(
    shape: JsonSchemaValue, definitions: dict[str, JsonSchemaValue]
) -> None:
    """Match the kernel's named argument checks, including nested records."""
    pending = [shape]
    visited: set[str] = set()
    while pending:
        node = pending.pop()
        if "$ref" in node:
            name = node["$ref"].removeprefix("#/$defs/")
            if name not in visited:
                visited.add(name)
                pending.append(definitions[name])
        if "properties" in node:
            node.setdefault("additionalProperties", False)
            pending.extend(node["properties"].values())
        # Traverse schema children only. Defaults can contain arbitrary JSON.
        for key in ("items", "additionalProperties"):
            if isinstance(child := node.get(key), dict):
                pending.append(child)
        for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
            pending.extend(node.get(key, ()))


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
        definitions = schema.setdefault("$defs", {})
        used = {_identifier(key) for key in (*definitions, name)}
        for key, shape in schemas.items():
            if key.endswith(".args"):
                _close_rpc_records(shape, definitions)
            if "$ref" in shape or (
                key.endswith(".result") and shape == {"type": "null"}
            ):
                continue
            base = _schema_name(name, key)
            definition = base
            suffix = 2
            while _identifier(definition) in used:
                definition = f"{base}{suffix}"
                suffix += 1
            used.add(_identifier(definition))
            definitions[definition] = shape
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
            "$defs": definitions,
        }
    return widgets


if __name__ == "__main__":
    json.dump(generate(), sys.stdout, indent=2)
    sys.stdout.write("\n")
