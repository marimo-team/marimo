# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import json
from xml.etree import ElementTree

import msgspec

from marimo._plugins import ui
from marimo._plugins.ui._contracts.slider import SliderConfig, SliderState


def _read_slider(slider: ui.slider) -> tuple[SliderConfig, SliderState]:
    element = ElementTree.fromstring(slider._inner_text)
    attrs = {
        name.removeprefix("data-"): json.loads(value)
        for name, value in element.attrib.items()
    }
    state = {"value": attrs.pop("initial-value")}
    contract = slider._contract
    config = msgspec.convert(attrs, type=contract.config)
    initial = msgspec.convert(state, type=contract.state)
    # Conversion drops unknown keys, so compare the full payload.
    assert (config, initial) == (attrs, state)
    return config, initial


def test_numeric_range() -> None:
    slider = ui.slider(1, 10, value=5.5)
    config, state = _read_slider(slider)

    assert "step" not in config
    assert config["steps"] == []
    assert state == {"value": 5.5}
    assert slider.value == 5.5

    slider._update(6.5)
    assert (slider._value_frontend, slider.value) == (6.5, 6.5)


def test_explicit_steps() -> None:
    slider = ui.slider(steps=[1, 3, 6], value=3, label="Size", show_value=True)
    config, state = _read_slider(slider)

    assert (config["start"], config["stop"], config["step"]) == (0, 2, 1)
    assert config["steps"] == [1, 3, 6]
    assert state == {"value": 1}
    assert slider.value == 3

    slider._update(2)
    assert (slider._value_frontend, slider.value) == (2, 6)
