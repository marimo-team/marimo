# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import sys
from typing import Any
from unittest.mock import patch

import narwhals.stable.v2 as nw
import pytest

from marimo._dependencies.dependencies import DependencyManager
from marimo._plugins.ui._impl.dataframes.transforms.apply import (
    apply_transforms_to_df,
)
from marimo._plugins.ui._impl.dataframes.transforms.types import (
    PivotTransform,
    ShuffleRowsTransform,
    TransformType,
    UniqueTransform,
)
from marimo._utils.narwhals_utils import as_eager_frame, is_narwhals_lazyframe


def _block_pyarrow() -> Any:
    """Make `import pyarrow` fail, as if PyArrow were not installed."""
    blocked: dict[str, None] = {
        name: None
        for name in list(sys.modules)
        if name == "pyarrow" or name.startswith("pyarrow.")
    }
    blocked["pyarrow"] = None
    return patch.dict(sys.modules, blocked)


def _collect(df: Any) -> nw.DataFrame[Any]:
    nw_df = nw.from_native(df)
    if is_narwhals_lazyframe(nw_df):
        nw_df = as_eager_frame(nw_df)
    return nw_df


@pytest.mark.requires("duckdb")
def test_unique_duckdb_relation_without_pyarrow() -> None:
    import duckdb

    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE t (A VARCHAR, B INTEGER)")
    con.execute("INSERT INTO t VALUES ('a', 1), ('a', 2), ('b', 3)")
    df = con.sql("SELECT * FROM t")
    transform = UniqueTransform(
        type=TransformType.UNIQUE, column_ids=["A"], keep="first"
    )
    with (
        _block_pyarrow(),
        patch.object(DependencyManager.pyarrow, "has", return_value=False),
    ):
        result = apply_transforms_to_df(df, transform)
        assert sorted(_collect(result).rows()) == [("a", 1), ("b", 3)]


@pytest.mark.requires("duckdb")
def test_pivot_duckdb_relation_without_pyarrow() -> None:
    import duckdb

    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE t (A VARCHAR, B INTEGER)")
    con.execute("INSERT INTO t VALUES ('a', 1), ('a', 2), ('b', 3)")
    df = con.sql("SELECT * FROM t")
    transform = PivotTransform(
        type=TransformType.PIVOT,
        column_ids=["B"],
        index_column_ids=["A"],
        value_column_ids=[],
        aggregation="count",
    )
    with (
        _block_pyarrow(),
        patch.object(DependencyManager.pyarrow, "has", return_value=False),
    ):
        result = apply_transforms_to_df(df, transform)
        assert sorted(_collect(result).rows()) == [("a",), ("b",)]


@pytest.mark.requires("duckdb")
def test_shuffle_duckdb_relation_without_pyarrow() -> None:
    import duckdb

    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE t (A INTEGER)")
    con.execute("INSERT INTO t VALUES (1), (2), (3)")
    df = con.sql("SELECT * FROM t")
    transform = ShuffleRowsTransform(type=TransformType.SHUFFLE_ROWS, seed=42)
    with (
        _block_pyarrow(),
        patch.object(DependencyManager.pyarrow, "has", return_value=False),
    ):
        result = apply_transforms_to_df(df, transform)
        assert sorted(_collect(result)["A"].to_list()) == [1, 2, 3]
