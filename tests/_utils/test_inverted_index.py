# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from marimo._utils.inverted_index import InvertedIndex


def test_add_files_values_under_keys() -> None:
    index: InvertedIndex[str, int] = InvertedIndex()

    index.add("a", 1)
    index.add("a", 2)
    index.add("a", 2)
    index.add("b", 1)

    assert index == {"a": {1, 2}, "b": {1}}


def test_discard_drops_keys_without_values() -> None:
    index: InvertedIndex[str, int] = InvertedIndex()
    index.add("a", 1)
    index.add("a", 2)

    index.discard("a", 3)
    index.discard("missing", 1)
    assert index == {"a": {1, 2}}

    index.discard("a", 1)
    assert index == {"a": {2}}

    index.discard("a", 2)
    assert index == {}
