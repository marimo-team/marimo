# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import Literal, get_args

import msgspec
import pytest

from marimo._ast.app_config import _AppConfig
from marimo._cli.development.schema import (
    _generate_schema_components,
    generate_server_api_schema,
)
from marimo._runtime import commands
from marimo._types.ids import CellId_t


class Payload(msgspec.Struct, rename="camel"):
    cell_id: CellId_t


class Read(msgspec.Struct, tag="read"):
    payload: Payload


class Write(msgspec.Struct, tag="write"):
    payloads: list[Payload]


def test_component_descriptions_are_independent_of_python_docstring_dedenting() -> (
    None
):
    class Described(msgspec.Struct):
        pass

    Described.__doc__ = (
        "Summary.\n\n    Details:\n        An indented example.\n    "
    )
    schemas = _generate_schema_components([], {"Described": Described})

    assert schemas["Described"]["description"] == (
        "Summary.\n\nDetails:\n    An indented example."
    )


def test_named_union_preserves_discriminator_and_transitive_brands() -> None:
    schemas = _generate_schema_components([], {"Action": Read | Write})

    assert sorted(
        schemas["Action"]["anyOf"], key=lambda schema: schema["$ref"]
    ) == [
        {"$ref": "#/components/schemas/Read"},
        {"$ref": "#/components/schemas/Write"},
    ]
    assert schemas["Action"]["discriminator"] == {
        "propertyName": "type",
        "mapping": {
            "read": "#/components/schemas/Read",
            "write": "#/components/schemas/Write",
        },
    }
    assert schemas["Payload"] == {
        "title": "Payload",
        "type": "object",
        "properties": {"cellId": {"$ref": "#/components/schemas/CellId"}},
        "required": ["cellId"],
    }
    assert schemas["CellId"] == {"type": "string", "format": "cell-id"}


def test_brands_in_dependencies_reachable_only_through_lists() -> None:
    schemas = _generate_schema_components([], {"Write": Write})

    assert schemas["Write"]["properties"]["payloads"] == {
        "type": "array",
        "items": {"$ref": "#/components/schemas/Payload"},
    }
    assert schemas["Payload"]["properties"]["cellId"] == {
        "$ref": "#/components/schemas/CellId"
    }
    assert schemas["CellId"] == {"type": "string", "format": "cell-id"}


def test_named_literal() -> None:
    schemas = _generate_schema_components(
        [], {"Status": Literal["ready", "running"]}
    )

    assert schemas["Status"] == {"enum": ["ready", "running"]}


def test_exporting_a_struct_under_its_own_name() -> None:
    schemas = _generate_schema_components([], {"Payload": Payload})

    assert schemas["Payload"] == {
        "title": "Payload",
        "type": "object",
        "properties": {"cellId": {"$ref": "#/components/schemas/CellId"}},
        "required": ["cellId"],
    }


@pytest.mark.parametrize("name", ["Payload", "CellId"])
def test_export_name_cannot_overwrite_a_dependency(name: str) -> None:
    with pytest.raises(ValueError, match=f"Schema export '{name}' conflicts"):
        _generate_schema_components([Payload], {name: Literal["other"]})


def test_openapi_exports_only_client_commands() -> None:
    schemas = generate_server_api_schema()["components"]["schemas"]
    command_names = {
        model.__name__
        for model in vars(commands).values()
        if isinstance(model, type) and issubclass(model, commands.Command)
    }

    assert all(
        "traceContext" not in schema.get("properties", {})
        for schema in schemas.values()
    )
    assert command_names & schemas.keys() == {
        command.__name__
        for command in (
            *get_args(commands.ClientCommand),
            commands.ExecuteCellCommand,
        )
    }


def test_openapi_preserves_brands_in_client_commands() -> None:
    schemas = generate_server_api_schema()["components"]["schemas"]

    assert schemas["ExecuteCellCommand"]["properties"]["cellId"] == {
        "$ref": "#/components/schemas/CellId",
    }
    assert schemas["UpdateUIElementCommand"]["properties"]["objectIds"] == {
        "type": "array",
        "items": {"$ref": "#/components/schemas/UIElementId"},
    }


def test_openapi_known_unions_reference_named_exports() -> None:
    schemas = generate_server_api_schema()["components"]["schemas"]

    assert {
        "NotificationMessage",
        "ClientCommand",
        "MarimoError",
        "DataType",
    } <= schemas.keys()
    assert schemas["KnownUnions"] == {
        "title": "KnownUnions",
        "deprecated": True,
        "description": (
            "Use the named NotificationMessage, ClientCommand, MarimoError, "
            "and DataType schemas directly."
        ),
        "type": "object",
        "properties": {
            "notification": {
                "$ref": "#/components/schemas/NotificationMessage"
            },
            "command": {"$ref": "#/components/schemas/ClientCommand"},
            "error": {"$ref": "#/components/schemas/MarimoError"},
            "data_type": {"$ref": "#/components/schemas/DataType"},
        },
        "required": ["notification", "command", "error", "data_type"],
    }


def test_config_schema_describes_resolved_settings_without_internal_tags() -> (
    None
):
    import json

    schemas = generate_server_api_schema()["components"]["schemas"]
    assert schemas["MarimoConfig"]["required"] == [
        "completion",
        "display",
        "formatting",
        "keymap",
        "runtime",
        "save",
        "server",
        "package_management",
        "ai",
        "language_servers",
        "diagnostics",
        "lint",
        "experimental",
        "snippets",
        "datasources",
        "file_browser",
        "sharing",
        "mcp",
        "venv",
        "cache",
        "signing",
    ]
    assert schemas["ExperimentalConfig"]["additionalProperties"] is True
    assert schemas["MCPServerStdioConfig"]["required"] == ["command"]
    assert schemas["MCPServerStreamableHttpConfig"]["required"] == ["url"]
    assert "__marimo_transport__" not in json.dumps(schemas)


def test_app_config_schema_preserves_factory_defaults() -> None:
    schema = generate_server_api_schema()["components"]["schemas"][
        "_AppConfig"
    ]
    assert schema["properties"]["auto_download"]["default"] == []
    assert "auto_download" not in schema["required"]
    for name, default in _AppConfig().asdict().items():
        assert schema["properties"][name]["default"] == default
