# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from marimo._ast.cell import CellConfig
from marimo._ast.codegen import generate_filecontents
from marimo._ast.compiler import compile_cell
from marimo._ast.parse import parse_notebook
from marimo._lint import run_check
from tests._runtime._helpers.performance import assert_call_budget

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize("size", [10, 500])
def test_check_compiles_each_cell_once(tmp_path: Path, size: int) -> None:
    codes = ["import math"] + [
        f"def f_{i}(x: int = g_{i}()) -> int:\n    return x"
        if i % 2
        else f"def g_{i - 1}() -> int:\n    return math.floor({i})"
        for i in range(1, size)
    ]
    path = tmp_path / "notebook.py"
    path.write_text(
        generate_filecontents(
            codes,
            ["setup"] + ["_"] * (size - 1),
            [CellConfig() for _ in codes],
        )
    )

    with assert_call_budget({compile_cell: size, parse_notebook: 1}):
        linter = run_check((str(path),), pipe=lambda _: None)

    (file_status,) = linter.files
    assert "MR003" in {d.code for d in file_status.diagnostics}
