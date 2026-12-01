# Copyright 2026 Marimo. All rights reserved.
"""Autoreload manager: owns `ModuleReloader` and `ModuleWatcher` on behalf of the kernel."""

from __future__ import annotations

import contextlib
import sys
from typing import TYPE_CHECKING, Literal

from marimo._runtime.reload.autoreload import ModuleReloader
from marimo._runtime.reload.module_watcher import ModuleWatcher
from marimo._utils.platform import is_pyodide

if TYPE_CHECKING:
    from collections.abc import Iterator

    from marimo._ast.cell import CellImpl
    from marimo._runtime.runner.hook_context import (
        OnFinishHookContext,
        PreExecutionHookContext,
    )
    from marimo._runtime.runtime import Kernel
    from marimo._types.ids import CellId_t

AutoReloadMode = Literal["off", "lazy", "autorun"]


class AutoreloadManager:
    """Owns ModuleReloader + ModuleWatcher and reacts to config changes."""

    def __init__(self, kernel: Kernel) -> None:
        self._kernel = kernel
        self._reloader: ModuleReloader | None = None
        self._watcher: ModuleWatcher | None = None
        self._running_cell: CellId_t | None = None
        self._run_scanned = False

        kernel._hooks.add_pre_execution(self._pre_execution_hook)
        # Re-arm the watcher after every kernel run, regardless of trigger.
        kernel._hooks.add_on_finish(self._on_finish_hook)

    @property
    def reloader(self) -> ModuleReloader | None:
        return self._reloader

    @property
    def watcher(self) -> ModuleWatcher | None:
        return self._watcher

    def update_from_config(self, mode: AutoReloadMode) -> None:
        """Start, stop, or swap the watcher/reloader to match `runtime.auto_reload`."""
        # Pyodide doesn't support hot module reloading.
        if (mode == "lazy" or mode == "autorun") and not is_pyodide():
            if self._reloader is None:
                self._reloader = ModuleReloader()

            if self._watcher is not None and self._watcher.mode != mode:
                self._watcher.stop()
                self._watcher = None

            if self._watcher is None:
                self._watcher = ModuleWatcher(
                    self._kernel.graph,
                    reloader=self._reloader,
                    enqueue_run_stale_cells=self._kernel._execute_stale_cells_callback,
                    mode=mode,
                )
        else:
            self._reloader = None
            if self._watcher is not None:
                self._watcher.stop()
                self._watcher = None

    def teardown(self) -> None:
        if self._watcher is not None:
            self._watcher.stop()
            self._watcher = None
        self._reloader = None

    def flag_if_imports_stale(self, cell: CellImpl) -> None:
        reloader = self._reloader
        if reloader is None:
            return
        if reloader.cell_uses_stale_modules(cell):
            self._kernel.graph.set_stale({cell.cell_id}, prune_imports=True)

    def forget_cell(self, cell_id: CellId_t) -> None:
        """Drop per-cell reload bookkeeping for a cell leaving the graph."""
        if self._reloader is not None:
            self._reloader.forget_cell(cell_id)

    @contextlib.contextmanager
    def run_scope(self) -> Iterator[None]:
        """Track scans for this runner and restore the outer run on exit."""
        outer_run_scanned = self._run_scanned
        self._run_scanned = False
        try:
            yield
        finally:
            self._run_scanned = outer_run_scanned

    def _pre_execution_hook(
        self, cell: CellImpl, ctx: PreExecutionHookContext
    ) -> None:
        del ctx
        # Only the runner fires this hook. Callbacks, RPCs and the debugger
        # reload without recording a run.
        self._running_cell = cell.cell_id

    @contextlib.contextmanager
    def cell_scope(self) -> Iterator[None]:
        """Reload modified modules on entry; record mtimes for newly-imported modules on exit."""
        cell_id, self._running_cell = self._running_cell, None
        if self._reloader is None:
            yield
            return
        snapshot = set(sys.modules)
        # Entry: skip stdlib/site-packages so cells don't pay for stat-ing
        # them. This is the perf-critical call.
        # Hold the lock across both so the watcher cannot see the reload
        # before the run record.
        with self._reloader.lock:
            # A run's cells share one scan. Edits made mid-run reach later
            # cells once the watcher records them in `stale_modules`.
            if (
                cell_id is None
                or not self._run_scanned
                or self._reloader.stale_modules
            ):
                self._reloader.check(
                    modules=sys.modules,
                    reload=True,
                    skip_non_user_modules=True,
                )
                if cell_id is not None:
                    self._run_scanned = True
            if cell_id is not None:
                self._reloader.record_cell_run(cell_id)
                # Ensure watcher queue is consistent with kernel state.
                graph = self._kernel.graph
                cell = graph.cells.get(cell_id)
                if (
                    cell is not None
                    and cell.stale
                    and not graph.is_any_ancestor_stale(cell_id)
                ):
                    cell.set_stale(stale=False)
        try:
            yield
        finally:
            # Exit: record mtimes for modules the cell just imported. Don't
            # skip here: `new_modules` is small (typically 0-3) and we need
            # an mtime baseline for newly-imported installed packages so the
            # next edit isn't silently treated as the initial state.
            new_modules = set(sys.modules) - snapshot
            self._reloader.check(
                modules={m: sys.modules[m] for m in new_modules},
                reload=False,
            )

    def _on_finish_hook(self, ctx: OnFinishHookContext) -> None:
        del ctx
        if self._watcher is not None:
            self._watcher.run_is_processed.set()
