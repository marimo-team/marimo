# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from dataclasses import dataclass
from types import NoneType

import pytest

from marimo._plugins.ui._contracts.model import RPC, ModelContract

pytest.importorskip("pydantic", minversion="2")

from scripts import generate_widget_contracts as generator


@dataclass
class SliderEvent:
    value: int


@dataclass
class ResetEvent:
    reset: bool


def test_inline_schemas_are_named_without_shadowing_union_members(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = ModelContract(
        id="slider.v1",
        config=dict,
        state=dict,
        messages=SliderEvent | ResetEvent,
        rpcs={
            "read_data": RPC(args=dict, result=int),
            "readData": RPC(args=dict, result=NoneType),
        },
    )
    monkeypatch.setattr(generator, "CONTRACTS", {"Slider": contract})
    generated = generator.generate()
    assert generated == generator.generate()
    bundle = generated["Slider"]
    defs = bundle["$defs"]
    assert bundle["messages"] == {"$ref": "#/$defs/SliderEvent2"}
    assert defs["SliderEvent"]["type"] == "object"
    assert {"$ref": "#/$defs/SliderEvent"} in defs["SliderEvent2"]["anyOf"]
    assert defs["SliderReadDataArgs"]["type"] == "object"
    assert defs["SliderReadDataResult"]["type"] == "integer"
    assert bundle["rpcs"]["readData"] == {
        "args": {"$ref": "#/$defs/SliderReadDataArgs2"},
        "result": {"type": "null"},
    }
