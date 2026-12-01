# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import gc
import threading
from typing import TYPE_CHECKING

import pytest

from marimo._utils.gc_pause import gc_paused

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def restore_gc() -> Iterator[None]:
    was_enabled = gc.isenabled()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()
        else:
            gc.disable()


def test_pauses_and_restores() -> None:
    gc.enable()
    with gc_paused():
        assert not gc.isenabled()
    assert gc.isenabled()


def test_keeps_collector_disabled_if_it_was() -> None:
    gc.disable()
    with gc_paused():
        assert not gc.isenabled()
    assert not gc.isenabled()


def test_restores_on_exception() -> None:
    gc.enable()
    with pytest.raises(ValueError), gc_paused():
        raise ValueError
    assert gc.isenabled()


def test_nested_only_outermost_restores() -> None:
    gc.enable()
    with gc_paused():
        with gc_paused():
            pass
        assert not gc.isenabled()
    assert gc.isenabled()


def test_overlapping_threads_only_last_exit_restores() -> None:
    gc.enable()
    entered = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with gc_paused():
            entered.set()
            release.wait()

    thread = threading.Thread(target=hold)
    with gc_paused():
        thread.start()
        entered.wait()
    assert not gc.isenabled()
    release.set()
    thread.join()
    assert gc.isenabled()


def test_decorator_preserves_return_value() -> None:
    @gc_paused()
    def f(x: int) -> int:
        assert not gc.isenabled()
        return x + 1

    gc.enable()
    assert f(1) == 2
    assert gc.isenabled()
