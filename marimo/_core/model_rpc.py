# Copyright 2026 Marimo. All rights reserved.
"""The marimo.rpc.v1 contract for model function calls."""

from __future__ import annotations

from typing import Any, Literal

import msgspec

from marimo._core import protocol
from marimo._core.errors import Invalid


class Call(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    contract: Literal["marimo.rpc.v1"]
    type: Literal["call"]
    function: str
    args: dict[str, Any]


def parse(request: protocol.SendModelRequest) -> Call:
    if request.buffers:
        raise Invalid("RPC calls do not accept buffers")
    try:
        return msgspec.convert(request.message, Call)
    except msgspec.ValidationError as e:
        raise Invalid(str(e)) from e


def error(code: str, message: str) -> dict[str, protocol.JsonValue]:
    return {
        "contract": "marimo.rpc.v1",
        "type": "error",
        "code": code,
        "message": message,
    }
