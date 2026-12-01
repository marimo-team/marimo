# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import gc
import os
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

# A pending collection can call back into the parser during entry.
_lock = threading.RLock()
_depth = 0
_was_enabled: bool | None = None


def _restore_gc() -> None:
    global _was_enabled
    if _was_enabled is not None:
        if _was_enabled:
            gc.enable()
        else:
            gc.disable()
        _was_enabled = None


def _reset_after_fork() -> None:
    global _lock, _depth
    _lock = threading.RLock()
    _depth = 0
    _restore_gc()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)


@contextmanager
def gc_paused() -> Iterator[None]:
    """Pause automatic cyclic garbage collection for allocation-heavy work.

    Overlapping pauses in the same interpreter share one depth count. The last
    exit restores the state seen by the first entry. A forked child starts
    with that state and an empty pause count. Usable as a decorator.
    """
    global _depth, _was_enabled
    lock = _lock
    with lock:
        # `< 1`, not `== 0`: a count that went wrong must not keep GC paused.
        if _depth < 1:
            _depth = 0
            _was_enabled = gc.isenabled()
        _depth += 1
        gc.disable()
    try:
        yield
    finally:
        # A child may unwind a context that was entered before the fork.
        if lock is _lock:
            with lock:
                _depth -= 1
                if _depth < 1:
                    _depth = 0
                    _restore_gc()
