# Copyright 2026 Marimo. All rights reserved.
"""Check the descriptive host schemas without enabling model publication."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import marimo as mo

ROOT = Path(__file__).resolve().parents[4]
CONTRACTS = ROOT / "protocols/host/experimental/model/contracts"
CATALOG = CONTRACTS / "ui.v1.json"
DEFINITIONS = json.loads(CATALOG.read_bytes())["$defs"]


def test_public_exports() -> None:
    assert DEFINITIONS.keys() - {"model"} == set(mo.ui.__all__)


@pytest.fixture(scope="module")
def validator():
    import msgspec

    jsonschema = pytest.importorskip("jsonschema")
    from referencing import Registry
    from referencing.jsonschema import DRAFT202012

    plugins = ROOT / "frontend/plugins.openapi.yaml"
    resources = {
        path.as_uri(): json.loads(path.read_bytes())
        for path in CONTRACTS.glob("*.v1.json")
    }
    resources[plugins.as_uri()] = msgspec.yaml.decode(plugins.read_bytes())
    registry = Registry().with_resources(
        (uri, DRAFT202012.create_resource(schema))
        for uri, schema in resources.items()
    )
    jsonschema.Draft202012Validator.check_schema(resources[CATALOG.as_uri()])
    return jsonschema.Draft202012Validator(
        {"$ref": CATALOG.as_uri()}, registry=registry
    )


def test_shared_contracts() -> None:
    for name, target in [
        ("batch", "dictionary"),
        ("experimental_data_editor", "data_editor"),
        ("run_button", "button"),
    ]:
        assert DEFINITIONS[name]["$ref"] == f"#/$defs/{target}"


def test_initial_wire_values(validator) -> None:
    child = mo.ui.dropdown({"one": 1}, value="one")
    elements = {
        "button": mo.ui.run_button(),
        "text": mo.ui.text("initial", kind="password"),
        "array": mo.ui.array([child]),
        "dictionary": mo.ui.dictionary({"item": child}),
        "form": child.form(),
        "range_slider": mo.ui.range_slider(steps=[10, 20, 40]),
        "table": mo.ui.table(["one", "two"]),
        "chat": mo.ui.chat(lambda *_: ""),
    }
    for name, element in elements.items():
        record = {
            "id": element._id,
            "contract": f"marimo.ui.{name}.v1",
            "state": {"value": element._value_frontend},
            "config": {
                **element._component_args,
                "label": element._args.label,
            },
        }
        validator.validate(json.loads(json.dumps(record)))
        assert set(DEFINITIONS[name]["x-rpc"]) == {
            function.name for function in element._args.functions
        }


def test_dataframe_functions() -> None:
    pd = pytest.importorskip("pandas")
    widget = mo.ui.dataframe(pd.DataFrame({"x": [1]}))
    assert set(DEFINITIONS["dataframe"]["x-rpc"]) == {
        function.name for function in widget._args.functions
    }


def test_panel_functions() -> None:
    pn = pytest.importorskip("panel")
    widget = mo.ui.panel(pn.widgets.IntSlider())
    assert set(DEFINITIONS["panel"]["x-rpc"]) == {
        function.name for function in widget._args.functions
    }


@pytest.mark.parametrize(
    ("name", "value", "valid"),
    [
        ("array", {"0": {"child": 5}}, True),
        ("array", [5], False),
        ("form", None, True),
        ("number", None, True),
        ("dropdown", "one", False),
        ("file", [["sample.txt", "YQ=="]], True),
        ("file", [["sample.txt"]], False),
        ("panel", {}, True),
        ("data_editor", {"edits": [{"columnIdx": 1, "type": "remove"}]}, True),
        ("data_editor", {"edits": [{"type": "remove"}]}, False),
        (
            "dataframe",
            {
                "transforms": [
                    {
                        "type": "filter_rows",
                        "where": {"type": "group", "children": []},
                    }
                ]
            },
            True,
        ),
        (
            "matplotlib",
            {"has_selection": True, "type": "lasso", "data": [[1, 2]]},
            True,
        ),
        (
            "matplotlib",
            {"has_selection": True, "type": "lasso", "data": [[1]]},
            False,
        ),
    ],
)
def test_wire_values(validator, name, value, valid) -> None:
    assert (
        validator.is_valid(
            {
                "id": "model",
                "contract": f"marimo.ui.{name}.v1",
                "config": {},
                "state": {"value": value},
            }
        )
        == valid
    )


def test_comm_state(validator) -> None:
    record = {
        "id": "widget",
        "contract": "anywidget.v1",
        "config": {},
        "state": {"count": 1, "buffers": [], "buffer_paths": []},
    }
    validator.validate(record)
    assert not validator.is_valid(
        {**record, "state": {"value": {"model_id": "widget"}}}
    )


def test_directory_rpc(validator, tmp_path: Path) -> None:
    import msgspec

    widget = mo.ui.file_browser(initial_path=str(tmp_path))
    (function,) = widget._args.functions
    rpc = f"{CATALOG.as_uri()}#/$defs/file_browser/x-rpc/{function.name}"
    args = {"path": str(tmp_path)}
    (tmp_path / "file.txt").touch()
    for direction, payload in [
        ("input", args),
        ("output", msgspec.to_builtins(function(args))),
    ]:
        schema = {"$ref": f"{rpc}/{direction}"}
        validator.evolve(schema=schema).validate(payload)
