# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import json
from xml.etree import ElementTree

import msgspec

from marimo._plugins import ui


def test_table_contract_preserves_the_wire_values() -> None:
    table = ui.table(
        [{"fruit": "apple", "count": 1}],
        selection="multi-cell",
        initial_selection=[("0", "fruit")],
        max_columns=None,
        column_widths={"fruit": 120},
        style_cell=lambda *_: {"color": "green"},
    )
    attrs = {
        name.removeprefix("data-"): json.loads(value)
        for name, value in ElementTree.fromstring(
            table._inner_text
        ).attrib.items()
    }
    state = {"value": attrs.pop("initial-value")}
    config = msgspec.convert(attrs, type=table._contract.config)
    assert msgspec.json.decode(msgspec.json.encode(config)) == attrs
    assert config["max-columns"] == "all"
    assert msgspec.convert(state, type=table._contract.state) == {
        "value": [{"rowId": "0", "columnName": "fruit"}]
    }
