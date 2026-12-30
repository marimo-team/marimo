# Copyright 2026 Marimo. All rights reserved.
"""Cache keys preserve distinctions observable by notebook code."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import pytest

from marimo._runtime.commands import ExecuteCellCommand
from marimo._save.stubs.lazy_stub import BLOB_SERIALIZERS
from marimo._types.ids import CellId_t
from tests._runtime._helpers.session import mocked_kernel_session

if TYPE_CHECKING:
    from pathlib import Path


def command(cell_id: int, code: str) -> ExecuteCellCommand:
    return ExecuteCellCommand(cell_id=CellId_t(str(cell_id)), code=code)


@pytest.mark.parametrize(
    ("before", "after", "expression", "expected"),
    [
        pytest.param(
            "np.zeros(1,dtype='int64')",
            "np.zeros(1,dtype='float64')",
            "str(x.dtype)",
            "float64",
            marks=pytest.mark.requires("numpy"),
        ),
        pytest.param(
            "np.arange(6).reshape(2,3)",
            "np.arange(6).reshape(2,1,3)",
            "x.shape",
            (2, 1, 3),
            marks=pytest.mark.requires("numpy"),
        ),
        pytest.param(
            "np.arange(4).reshape(2,2)",
            "np.arange(4).reshape(2,2).T",
            "x.tolist()",
            [[0, 2], [1, 3]],
            marks=pytest.mark.requires("numpy"),
        ),
        ("True", "1", "type(x).__name__", "int"),
        pytest.param(
            "np.int64(2)",
            "bytes(2)",
            "type(x).__name__",
            "bytes",
            marks=pytest.mark.requires("numpy"),
        ),
        pytest.param(
            "np.int64(2)",
            "np.int32(2)",
            "type(x).__name__",
            "int32",
            marks=pytest.mark.requires("numpy"),
        ),
        ("{'a':1,'b':2}", "{'b':2,'a':1}", "list(x)", ["b", "a"]),
    ],
    ids=[
        "array-dtype",
        "array-shape",
        "array-transpose",
        "bool-int",
        "numpy-scalar-bytes",
        "numpy-scalar-width",
        "dict-order",
    ],
)
async def test_argument_change_invalidates(
    before: str, after: str, expression: str, expected: Any
) -> None:
    imports = "import marimo as mo"
    if "np." in before or "np." in after:
        imports += "\nimport numpy as np"
    with mocked_kernel_session() as tk:
        k = tk.kernel
        await k.run(
            [
                command(0, imports),
                command(1, f"x={before}"),
                command(
                    2,
                    f"@mo.cache\ndef f(x):\n    return {expression}\nresult=f(x)",
                ),
            ]
        )
        assert "result" in k.globals
        await k.run([command(1, f"x={after}")])
        assert k.globals["result"] == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2**64", "int"),
        ("1j", "complex"),
        ("{1:1,'a':2}", "dict"),
        ("{1,'a'}", "set"),
    ],
    ids=["large-int", "complex", "mixed-dict-keys", "mixed-set"],
)
async def test_valid_python_arguments_remain_callable(
    value: str, expected: str
) -> None:
    with mocked_kernel_session() as tk:
        await tk.kernel.run(
            [
                command(0, "import marimo as mo"),
                command(
                    1,
                    f"@mo.cache\ndef f(x):\n    return type(x).__name__\nresult=f({value})",
                ),
            ]
        )
        assert tk.kernel.globals.get("result") == expected


_FRAME = "_partners = pl.DataFrame({'type': [*_types, 'Z']})"


@pytest.mark.requires("polars")
@pytest.mark.parametrize(
    "definition",
    [
        "_unrelated = other + 1\n_types = chosen\n" + _FRAME,
        "_types, _ignored = chosen, other\n" + _FRAME,
        "for _types, _ignored in [(chosen, other)]:\n    pass\n" + _FRAME,
        "if chosen == ['A']:\n    _types = ['A']\nelse:\n    _types = ['B']\n"
        + _FRAME,
        (
            "if chosen == ['A']:\n    _partners = pl.DataFrame({'type': ['A', 'Z']})\n"
            "else:\n    _partners = pl.DataFrame({'type': ['B', 'Z']})"
        ),
        "_partners, _ignored = pl.DataFrame({'type': [*chosen, 'Z']}), other",
        "for _partners, _ignored in [(pl.DataFrame({'type': [*chosen, 'Z']}), other)]:\n    pass",
        "_partners = pl.DataFrame({'type': [*chosen, 'Z'], 'weight': [1., 2.]})",
        "_partners = pl.DataFrame({'type': [*chosen, 'Z']}, schema={'type': pl.Object})",
        "_partners = pl.LazyFrame({'type': [*chosen, 'Z']})",
        (
            "_selection = chosen\n"
            "if _selection == ['A']:\n    _partners = pl.DataFrame({'type': ['A', 'Z']}, schema={'type': pl.Object})\n"
            "else:\n    _partners = pl.DataFrame({'type': ['B', 'Z']}, schema={'type': pl.Object})"
        ),
    ],
    ids=[
        "independent",
        "unpacking",
        "loop",
        "conditional",
        "frame-conditional",
        "frame-unpacking",
        "frame-loop",
        "direct",
        "object",
        "lazy",
        "object-conditional",
    ],
)
async def test_persistent_cache_same_cell_dataframe(
    tmp_path: Path, definition: str
) -> None:
    await _check_frame_cache(tmp_path, definition)


@pytest.mark.requires("polars")
@pytest.mark.parametrize("limit", ["_MAX_FRAME_BYTES", "_MAX_FRAME_CELLS"])
async def test_large_frame_uses_inputs_without_ipc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setattr(f"marimo._save.hash.{limit}", 1)
    serialize = Mock(wraps=BLOB_SERIALIZERS["arrow"])
    monkeypatch.setitem(BLOB_SERIALIZERS, "arrow", serialize)
    await _check_frame_cache(
        tmp_path,
        "_partners = pl.DataFrame({'type': [*chosen, 'Z'], 'weight': [1., 2.]})",
    )
    serialize.assert_not_called()


async def _check_frame_cache(tmp_path: Path, definition: str) -> None:
    results = []
    for chosen, other, edit in [
        ("A", 1, ""),
        ("B", 1, ""),
        ("B", 2, ""),
        ("B", 2, ""),
        ("B", 2, "_partners = _partners.clone()\n"),
    ]:
        with mocked_kernel_session() as tk:
            await tk.kernel.run(
                [
                    command(0, "import marimo as mo\nimport polars as pl"),
                    command(1, f"chosen = [{chosen!r}]"),
                    command(2, f"other = {other}"),
                    command(
                        3,
                        "_unused = other\n"
                        f"{definition}\n{edit}"
                        f"with mo.persistent_cache('partners', save_path={str(tmp_path)!r}) as cache:\n"
                        "    seen = (_partners.collect() if isinstance(_partners, pl.LazyFrame) "
                        "else _partners)['type'].to_list()",
                    ),
                ]
            )
            glbls = tk.kernel.globals
            results.append((glbls["seen"], glbls["cache"].hit))

    assert results == [
        (["A", "Z"], False),
        (["B", "Z"], False),
        (["B", "Z"], True),
        (["B", "Z"], True),
        (["B", "Z"], False),
    ]
