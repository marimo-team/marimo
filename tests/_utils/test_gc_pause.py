# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import gc
import multiprocessing
import threading
from typing import TYPE_CHECKING

import pytest

from marimo._utils import gc_pause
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


def test_restores_initially_disabled_collector_after_enable() -> None:
    gc.disable()
    with gc_paused():
        gc.enable()
    assert not gc.isenabled()


def test_recovers_from_a_depth_below_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gc_pause, "_depth", -1)
    gc.enable()
    with gc_paused():
        assert not gc.isenabled()
    assert gc.isenabled()
    assert gc_pause._depth == 0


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


@pytest.mark.timeout(10)
def test_entry_can_be_reentered_during_gc_state_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    is_enabled = gc.isenabled

    def reenter() -> bool:
        monkeypatch.setattr(gc, "isenabled", is_enabled)
        with gc_paused():
            assert not is_enabled()
        return is_enabled()

    gc.enable()
    monkeypatch.setattr(gc, "isenabled", reenter)
    with gc_paused():
        assert not is_enabled()
    assert is_enabled()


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


def _check_gc_in_forked_process() -> None:
    assert gc.isenabled()
    with gc_paused():
        assert not gc.isenabled()
    assert gc.isenabled()


@pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(),
    reason="requires the fork start method",
)
def test_forked_child_discards_inherited_pause() -> None:
    gc.enable()
    context = multiprocessing.get_context("fork")
    child = context.Process(target=_check_gc_in_forked_process)
    with gc_paused():
        child.start()
        try:
            child.join(timeout=10)
            assert child.exitcode == 0
        finally:
            if child.is_alive():
                child.kill()
                child.join()
            child.close()
        assert not gc.isenabled()
    assert gc.isenabled()


def test_decorator_preserves_return_value() -> None:
    @gc_paused()
    def f(x: int) -> int:
        assert not gc.isenabled()
        return x + 1

    gc.enable()
    assert f(1) == 2
    assert gc.isenabled()
