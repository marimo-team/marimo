# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from dataclasses import dataclass
from types import NoneType

import pytest

from marimo._plugins.ui._contracts.model import RPC, ModelContract
from marimo._plugins.ui._contracts.table import SearchTableArgs
from marimo._utils.parse_dataclass import parse_raw

pytest.importorskip("pydantic", minversion="2")

from scripts import generate_widget_contracts as generator


def test_rpc_input_records_match_the_kernel_parser() -> None:
    table = generator.generate()["Table"]["$defs"]
    for name in ("SearchTableArgs", "SortArgs", "FilterGroup", "EmptyArgs"):
        assert table[name]["additionalProperties"] is False
    assert "additionalProperties" not in table["SearchTableResponse"]

    page = {"page_size": 3, "page_number": 0}
    for extra in (
        {"qurey": "tea"},
        {"sort": [{"by": "fruit", "descending": True, "extra": 4}]},
        {"filters": {"children": [{"children": [], "extra": 4}]}},
    ):
        with pytest.raises(ValueError):
            parse_raw(page | extra, SearchTableArgs, strict_numbers=True)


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
