# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from marimo._runtime.commands import (
    InvokeModelFunctionCommand,
    ModelCustomMessage,
    SendModelCommand,
    UpdateModelCommand,
    kebab_case,
)
from marimo._types.ids import RequestId, UIElementId, WidgetModelId


def test_kebab_case() -> None:
    assert kebab_case("SomeSQLCommand") == "some-sql"
    assert kebab_case("SomeSQL") == "some-sql"
    assert kebab_case("MyNotificationCommand") == "my-notification"


def test_model_commands_omit_private_data_from_logs() -> None:
    for command in (
        UpdateModelCommand(UIElementId("widget"), {"value": "private"}, "r"),
        SendModelCommand(
            WidgetModelId("widget"),
            ModelCustomMessage("private"),
            [b"private-buffer"],
        ),
        InvokeModelFunctionCommand(
            RequestId("r"), "widget", "private-function", {"arg": "private"}
        ),
    ):
        assert "private" not in str(command)
