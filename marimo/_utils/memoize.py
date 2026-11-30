# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache, wraps
from typing import TYPE_CHECKING, ParamSpec, Protocol, TypeVar, cast

if TYPE_CHECKING:
    from collections.abc import Callable

T = TypeVar("T")
P = ParamSpec("P")

sentinel = object()  # Unique sentinel object


def memoize_last_value(func: Callable[P, T]) -> Callable[P, T]:
    """
    This differs from functools.lru_cache in that is checks for
    object identity for positional arguments instead of equality
    which for functools requires the arguments to be hashable.
    """
    last_args: tuple[object, ...] = ()
    last_kwargs: dict[str, object] = {}
    last_output: T = cast(T, sentinel)

    def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        nonlocal last_args, last_kwargs, last_output

        if last_output is not sentinel:
            # Check positional arguments by identity
            if len(args) == len(last_args):
                for i in range(len(args)):
                    if args[i] is not last_args[i]:
                        break
                else:
                    # Check keyword arguments by equality
                    if kwargs == last_kwargs:
                        return last_output

        result: T = func(*args, **kwargs)

        last_args = args
        last_kwargs = kwargs
        last_output = result

        return result

    return wrapper


T_co = TypeVar("T_co", covariant=True)


class CopyingCache(Protocol[P, T_co]):
    def __call__(self, *args: P.args, **kwargs: P.kwargs) -> T_co: ...

    cache_clear: Callable[[], None]


def lru_cache_with_copy(
    *, maxsize: int, copy_result: Callable[[T], T] = deepcopy
) -> Callable[[Callable[P, T]], CopyingCache[P, T]]:
    """Cache owned results and return an isolated result on every call.

    Arguments must be hashable and include all inputs that affect the result.
    Results must have no external mutable aliases. `maxsize` must be positive.
    `copy_result` must isolate mutable state. It defaults to `deepcopy`.
    If copying exceeds the recursion limit, recompute a fresh result.
    Function exceptions are not cached. `cache_clear()` releases cached results.
    """
    if maxsize <= 0:
        raise ValueError("maxsize must be positive")

    def decorate(func: Callable[P, T]) -> CopyingCache[P, T]:
        cached = lru_cache(maxsize=maxsize)(func)
        call = cast("Callable[P, T]", cached)

        @wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            value = call(*args, **kwargs)
            try:
                return copy_result(value)
            except RecursionError:
                return func(*args, **kwargs)

        result = cast(CopyingCache[P, T], wrapper)
        result.cache_clear = cached.cache_clear
        return result

    return decorate
