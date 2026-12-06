# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import cProfile
import gc
import tracemalloc
from contextlib import contextmanager
from inspect import unwrap
from typing import TYPE_CHECKING, Any, TypeVar

import pytest

from tests.utils import assert_call_counts

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from contextlib import AbstractContextManager
    from typing import NoReturn, Protocol

    class _ClearableCache(Protocol):
        def cache_clear(self) -> None: ...


K = TypeVar("K")
V = TypeVar("V")


@contextmanager
def isolated_caches(*caches: _ClearableCache) -> Iterator[Callable[[], None]]:
    """Start and finish cold. Call the yielded reset to replay an operation cold."""

    def clear() -> None:
        for cache in caches:
            cache.cache_clear()

    clear()
    try:
        yield clear
    finally:
        clear()


@contextmanager
def assert_call_budget(
    budgets: Mapping[Callable[..., Any], int],
) -> Iterator[None]:
    """Bound calls to Python functions during a synchronous or async operation.

    Count work instead of elapsed time so checks tolerate loaded CI machines.
    Pass the original function (or bound method), not a mock. Decorated
    functions are unwrapped to count their bodies. Use separate budgets for
    setup, per-run, and per-cell work; parameterize notebook sizes to catch
    scans accidentally moved inside cell loops. For coroutines, the profiler
    counts each resume as another call.
    """
    functions = {
        unwrap(function): limit for function, limit in budgets.items()
    }
    profiler = cProfile.Profile()
    with profiler:
        yield
    counts = {entry.code: entry.callcount for entry in profiler.getstats()}
    for function, limit in functions.items():
        count = counts.get(function.__code__, 0)
        assert count <= limit, (
            f"{function.__qualname__}: {count} calls exceeds budget of {limit}"
        )


def assert_no_cell_compilation() -> AbstractContextManager[None]:
    """Guard source-only notebook reads, including in server request threads."""
    return assert_call_counts({"marimo._ast.compiler.compile_cell": 0})


class LookupOnlyDict(dict[K, V]):
    """A dict that counts lookups by key and fails when it is scanned.

    Swap it in for a collection that grows with the notebook to check that an
    operation touches only the entries it needs.
    """

    lookups = 0

    def __getitem__(self, key: K) -> V:
        self.lookups += 1
        return super().__getitem__(key)

    def get(self, key: K, default: Any = None) -> Any:
        self.lookups += 1
        return super().get(key, default)

    def _scan(self, *_args: object) -> NoReturn:
        pytest.fail("Scanned a collection that must be looked up by key")

    __iter__ = keys = values = items = _scan  # type: ignore[assignment]


@contextmanager
def assert_memory_budget(limit: int) -> Iterator[None]:
    """Bound the peak memory, in bytes, that an operation allocates.

    Catches work that call and lookup counts can't see, such as copying a
    growing list on every step.
    """
    was_tracing = tracemalloc.is_tracing()
    if not was_tracing:
        tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        before, _ = tracemalloc.get_traced_memory()
        yield
        _, peak = tracemalloc.get_traced_memory()
    finally:
        if not was_tracing:
            tracemalloc.stop()
    allocated = peak - before
    assert allocated <= limit, (
        f"allocated {allocated} bytes, which exceeds budget of {limit}"
    )


@contextmanager
def assert_gc_budget(collections: int) -> Iterator[None]:
    """Bound cyclic garbage collections during an operation.

    Use this to check that allocation-heavy work runs under `gc_paused()`.
    The threshold is lowered so that unpaused work collects many times;
    budget for the few collections that allocations around the pause cause.
    """
    count = 0

    def on_collection(phase: str, info: dict[str, int]) -> None:
        nonlocal count
        del info
        count += phase == "start"

    threshold = gc.get_threshold()
    gc.set_threshold(10)
    gc.callbacks.append(on_collection)
    try:
        yield
    finally:
        gc.callbacks.remove(on_collection)
        gc.set_threshold(*threshold)
    assert count <= collections, (
        f"{count} garbage collections exceeds budget of {collections}"
    )
