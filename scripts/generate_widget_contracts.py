# Copyright 2026 Marimo. All rights reserved.
"""Print one self-contained JSON Schema bundle per widget."""

from __future__ import annotations

import json
import sys
from typing import Any

from pydantic import TypeAdapter

from marimo._plugins.ui._contracts.slider import SLIDER_CONTRACT

CONTRACTS = {"Slider": SLIDER_CONTRACT}


def generate() -> dict[str, Any]:
    widgets = {}
    for name, contract in CONTRACTS.items():
        types = {"config": contract.config, "state": contract.state}
        refs, schema = TypeAdapter.json_schemas(
            [
                (key, "validation", TypeAdapter(cls))
                for key, cls in types.items()
            ]
        )
        schemas = {key: ref for (key, _), ref in refs.items()}
        widgets[name] = {
            "id": contract.id,
            "config": schemas["config"],
            "state": schemas["state"],
            "$defs": schema["$defs"],
        }
    return widgets


if __name__ == "__main__":
    json.dump(generate(), sys.stdout, indent=2)
    sys.stdout.write("\n")
