# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import csv
import io
from unittest.mock import patch

import pytest

from marimo._plugins.ui._impl.tables import default_table
from marimo._plugins.ui._impl.tables.utils import get_table_manager


@pytest.mark.parametrize("backend", ["default", "pandas", "polars"])
@pytest.mark.parametrize("separator", [",", ";", "\t"])
@pytest.mark.parametrize("decimal_comma", [False, True])
def test_csv_decimal_separator(
    backend: str, separator: str, decimal_comma: bool
) -> None:
    data = {
        "amount": [3.1416, -1234.5],
        "count": [1, 2],
        "text": ["3.14", "a,b"],
    }
    if backend != "default":
        library = pytest.importorskip(backend)
        data = library.DataFrame(data)
    manager = get_table_manager(data)
    output = manager.to_csv(
        separator=separator, decimal_comma=decimal_comma
    ).decode()
    rows = list(csv.reader(io.StringIO(output), delimiter=separator))
    assert rows == [
        ["amount", "count", "text"],
        ["3,1416" if decimal_comma else "3.1416", "1", "3.14"],
        ["-1234,5" if decimal_comma else "-1234.5", "2", "a,b"],
    ]
    if decimal_comma and separator == ",":
        assert '"3,1416"' in output
    if not decimal_comma:
        assert output == manager.to_csv(separator=separator).decode()


def test_sparse_csv_formats_only_present_cells() -> None:
    manager = get_table_manager([{"a": 1}, {"b": "x,y"}, {"c": 2.5}])
    with patch.object(
        default_table, "_to_csv_cell", wraps=default_table._to_csv_cell
    ) as format_cell:
        output = manager.to_csv_str()
    assert output == 'a,b,c\n1,,\n,"x,y",\n,,2.5\n'
    assert format_cell.call_count == 3
