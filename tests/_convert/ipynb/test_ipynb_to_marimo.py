# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from marimo._convert.converters import MarimoConvert
from marimo._convert.ipynb.to_ir import convert_from_ipynb_to_notebook_ir
from tests.mocks import snapshotter

snapshot = snapshotter(__file__)

DIR_PATH = Path(__file__).parent / "fixtures" / "ipynb"


@pytest.mark.parametrize("ipynb_path", DIR_PATH.glob("*.ipynb"))
def test_ipynb_to_marimo_snapshots(ipynb_path: Path) -> None:
    contents = ipynb_path.read_text()
    ir = convert_from_ipynb_to_notebook_ir(contents)
    converted = MarimoConvert.from_ir(ir).to_py()

    converted = re.sub(r"__generated_with = .*\n", "", converted)
    converted = re.sub(r"# requires-python = .*\n", "", converted)
    snapshot(
        f"converted_{ipynb_path.name.replace('.ipynb', '.py.txt')}",
        converted,
    )


def test_ipynb_to_marimo_null_cell_name() -> None:
    notebook = {
        "cells": [
            {
                "cell_type": "code",
                "metadata": {"marimo": {"name": None}},
                "source": ["x = 1"],
                "outputs": [],
                "execution_count": None,
            }
        ],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 5,
    }

    py = MarimoConvert.from_ipynb(json.dumps(notebook)).to_py()

    assert "def _():\n    x = 1" in py


def _convert_code_cells(*sources: str) -> str:
    cells = [{"cell_type": "code", "source": s} for s in sources]
    return MarimoConvert.from_ipynb(json.dumps({"cells": cells})).to_py()


@pytest.mark.parametrize(
    ("sources", "expected"),
    [
        (
            [
                "count = 0",
                "def bump():\n    global count\n    count += 1\nbump()\nprint('count', count)",
            ],
            "count 1",
        ),
        (
            [
                "count = 0\ndef get():\n    global count\n    return count\nprint(get())",
                "count = 1",
                "print(count)",
            ],
            "0\n1",
        ),
        (
            [
                "count = 0",
                "print(count)",
                "count = 1",
                "def get():\n    global count\n    return count\nprint(get())",
            ],
            "0\n1",
        ),
        (
            [
                "count = 0",
                "count = 1",
                "def get(count_1):\n    global count\n    return count\nprint(get(100))",
            ],
            "1",
        ),
        (
            [
                "count = 0",
                "count = 1\ndef get(_count):\n    global count\n    return count\nprint(get(100))",
            ],
            "1",
        ),
        (
            [
                "count = 0",
                "count = 1",
                (
                    "def get():\n"
                    "    global count\n"
                    "    count_1 = 10\n"
                    "    import math as count_2\n"
                    "    return count, count_1, count_2.floor(2.5)\n"
                    "print(get())"
                ),
            ],
            "(1, 10, 2)",
        ),
        (
            [
                "import math",
                "import math\ndef f():\n    global math\n    return math.pi\nprint(f())",
            ],
            "3.141592653589793",
        ),
    ],
)
def test_global_bindings(
    tmp_path: Path, sources: list[str], expected: str
) -> None:
    script = tmp_path / "converted.py"
    script.write_text(_convert_code_cells(*sources))
    result = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected


@pytest.mark.parametrize("update", ["count += 1", "import math as count"])
def test_global_conflict_preserves_bindings(
    update: str, caplog: pytest.LogCaptureFixture
) -> None:
    py = _convert_code_cells(
        "count = 0\nx = 1",
        "print(count)",
        f"def bump():\n    global count\n    {update}\nx = 2",
        "print(count)",
    )
    assert "global count" in caplog.text
    assert "count = 0" in py
    assert "global count" in py
    assert update in py
    assert py.count("print(count)") == 2
    assert "_x = 1" in py
    assert "_x = 2" in py


def test_global_update_with_unrelated_redefinition() -> None:
    py = _convert_code_cells(
        "x = 1",
        "items = []",
        "def add(x):\n    global items\n    items += [x]\nadd(x)",
        "x = 2",
        "print(x, items)",
    )
    assert "items += [x]" in py
    assert "print(x_1, items)" in py


@pytest.mark.parametrize("prefix", [[], ["count = 0"]])
def test_global_update_keeps_import_binding(
    prefix: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    py = _convert_code_cells(
        *prefix,
        "from math import pi as count",
        "def bump():\n    global count\n    count += 1\nbump()\nprint(count)",
    )
    assert "global count" in caplog.text
    assert "from math import pi as count" in py
    assert "_count" not in py
    assert "count_1" not in py


def test_private_global_update(caplog: pytest.LogCaptureFixture) -> None:
    _convert_code_cells(
        "_count = 0",
        "def bump():\n    global _count\n    _count += 1\nbump()\nprint(_count)",
    )
    assert "global _count" in caplog.text
    assert "cell-private" in caplog.text


def test_module_global_import(caplog: pytest.LogCaptureFixture) -> None:
    py = _convert_code_cells("count = 0", "global count\nimport math as count")
    assert "import math as count" in py
    assert "global count" in caplog.text


@pytest.mark.parametrize(
    ("sources", "expected"),
    [
        pytest.param(
            [
                "total = 0",
                "for n in [1, 2, 3]:\n    total = total + n\nprint(total)",
            ],
            "6",
            id="for-loop-reassignment",
        ),
        pytest.param(
            [
                "total = 0",
                "for n in [1, 2, 3]:\n    total += n\nprint(total)",
            ],
            "6",
            id="for-loop-aug-assign",
        ),
        pytest.param(
            [
                "total = 10",
                "for n in []:\n    total = total + n\nprint(total)",
            ],
            "10",
            id="for-loop-zero-iterations",
        ),
        pytest.param(
            [
                "x = 5",
                "if x > 10:\n    x = 10\nprint(x)",
            ],
            "5",
            id="conditional-not-taken",
        ),
        pytest.param(
            [
                "x = 20",
                "if x > 10:\n    x = 10\nprint(x)",
            ],
            "10",
            id="conditional-taken",
        ),
        pytest.param(
            [
                "x = 1",
                "while x < 10:\n    x = x * 2\nprint(x)",
            ],
            "16",
            id="while-loop",
        ),
        pytest.param(
            [
                "x = 'fallback'",
                "try:\n    int('bad')\n    x = 'ok'\nexcept ValueError:\n    pass\nprint(x)",
            ],
            "fallback",
            id="try-except-fallback",
        ),
        pytest.param(
            [
                "a = 1",
                "a += 2\nprint(a)",
            ],
            "3",
            id="top-level-aug-assign",
        ),
    ],
)
def test_loop_and_conditional_redefinitions_execute_correctly(
    tmp_path: Path, sources: list[str], expected: str
) -> None:
    script = tmp_path / "converted.py"
    script.write_text(_convert_code_cells(*sources))
    result = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected
