# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from functools import wraps
from typing import TYPE_CHECKING, Any

import pytest

from tests._runtime._helpers.performance import (
    LookupOnlyDict,
    assert_call_budget,
    assert_memory_budget,
)

if TYPE_CHECKING:
    from collections.abc import Callable


def test_call_budget_counts_decorated_bound_methods() -> None:
    class Work:
        def run(self) -> None:
            pass

    work = Work()

    @wraps(work.run)
    def run() -> None:
        work.run()

    with assert_call_budget({work.run: 1, run: 1}):
        run()

    def run_twice() -> None:
        run()
        run()

    with (
        pytest.raises(AssertionError, match="2 calls exceeds budget of 1"),
        assert_call_budget({run: 1}),
    ):
        run_twice()


def test_lookup_only_dict_counts_lookups() -> None:
    items = LookupOnlyDict({"a": 1})
    items["b"] = 2

    assert items["a"] == 1
    assert items.get("b") == 2
    assert items.get("missing") is None
    assert "a" in items
    assert len(items) == 2
    assert items.lookups == 3


@pytest.mark.parametrize(
    "scan",
    [
        list,
        dict,
        sorted,
        lambda items: items.keys(),
        lambda items: items.values(),
        lambda items: items.items(),
        lambda items: [key for key in items],
    ],
)
def test_lookup_only_dict_fails_when_scanned(
    scan: Callable[[Any], Any],
) -> None:
    with pytest.raises(pytest.fail.Exception, match="looked up by key"):
        scan(LookupOnlyDict({"a": 1}))


def test_memory_budget_bounds_peak_allocations() -> None:
    with assert_memory_budget(10_000):
        _ = bytearray(1_000)

    with (
        pytest.raises(AssertionError, match="exceeds budget of 10000"),
        assert_memory_budget(10_000),
    ):
        # Counted even though it is freed before the block ends
        _ = bytearray(1_000_000)
