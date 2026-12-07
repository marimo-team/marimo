# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TypeVar

K = TypeVar("K")
V = TypeVar("V")


class InvertedIndex(dict[K, set[V]]):
    """Maps each key to the values filed under it, to look up instead of scan.

    A key is present only while it has values: unlike `defaultdict(set)`,
    reads don't create entries, and `discard` drops a key with its last value.
    """

    def add(self, key: K, value: V) -> None:
        """File `value` under `key`."""
        values = self.get(key)
        if values is None:
            self[key] = {value}
        else:
            values.add(value)

    def discard(self, key: K, value: V) -> None:
        """Remove `value` from under `key`, if present."""
        values = self.get(key)
        if values is None:
            return
        values.discard(value)
        if not values:
            del self[key]
