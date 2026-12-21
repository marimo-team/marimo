# Copyright 2026 Marimo. All rights reserved.
"""Execution attempts reported by the kernel.

An attempt has one identity from planning through completion, even when
compilation fails or the cell is skipped. Output keeps that identity after
completion, so a background thread cannot write into a later attempt. An
attempt planned for source that changes before it runs is superseded by a
new one rather than evaluating code it was not planned for.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import RLock
from typing import Literal
from uuid import uuid4

from marimo._core.code import code_fingerprint as source_fingerprint
from marimo._core.protocol import Revision
from marimo._messaging.context import (
    EXECUTION_CTX,
    RUN_ID_CTX,
    execution_id_context,
)
from marimo._messaging.notification import ExecutionNotification
from marimo._messaging.notification_utils import broadcast_notification
from marimo._runtime.context.utils import get_mode
from marimo._runtime.scratch import SCRATCH_CELL_ID
from marimo._types.ids import CellId_t
from marimo._utils.code import hash_code


@dataclass
class ExecutionAttempt:
    """One planned evaluation of a cell, including its output identity."""

    cell_id: CellId_t
    code: str
    """The source the attempt was planned for."""
    id: str = field(default_factory=lambda: str(uuid4()))
    run_id: str | None = field(default_factory=lambda: RUN_ID_CTX.get(None))
    completed: bool = False
    depends_on: dict[str, Revision | None] | None = None
    _lock: RLock = field(
        default_factory=RLock, init=False, repr=False, compare=False
    )

    @classmethod
    def plan(
        cls, cell_id: CellId_t, code: str, code_fingerprint: str | None = None
    ) -> ExecutionAttempt:
        attempt = cls(cell_id, code=code)
        include_source = cell_id == SCRATCH_CELL_ID and get_mode() != "run"
        parent = EXECUTION_CTX.get()
        broadcast_notification(
            ExecutionNotification(
                execution_id=attempt.id,
                cell_id=cell_id,
                run_id=attempt.run_id,
                phase="planned",
                code_fingerprint=(
                    code_fingerprint
                    if code_fingerprint is not None
                    else source_fingerprint(code)
                ),
                code=code if include_source else None,
                code_hash=None if include_source else hash_code(code),
                caused_by=(
                    parent.id
                    if parent is not None and parent.run_id == attempt.run_id
                    else None
                ),
            )
        )
        return attempt

    def activate(self) -> execution_id_context:
        """Attribute output in this context to the attempt."""
        return execution_id_context(self.cell_id, self.id, self)

    def start(self) -> None:
        self._notify("running")

    def finish(self) -> None:
        """Complete the attempt after its output and errors are reported."""
        with self._lock:
            if self.completed:
                return
            self.completed = True
        self._notify("completed")

    def supersede(self) -> None:
        """End the attempt unrun, because a newer attempt replaces it.

        The cell's source changed while this attempt waited, so the source
        it was planned for will not run.
        """
        with self._lock:
            if self.completed:
                return
            self.completed = True
        broadcast_notification(
            ExecutionNotification(
                execution_id=self.id,
                cell_id=self.cell_id,
                run_id=self.run_id,
                phase="completed",
                skipped="superseded",
            )
        )

    def advance_inputs(self, revisions: dict[str, Revision]) -> None:
        """Keep this attempt current against the values it updated itself."""
        with self._lock:
            if self.completed or self.depends_on is None:
                return
            self.depends_on.update(
                (name, revision)
                for name, revision in revisions.items()
                if name in self.depends_on
            )

    def _notify(self, phase: Literal["running", "completed"]) -> None:
        broadcast_notification(
            ExecutionNotification(
                execution_id=self.id,
                cell_id=self.cell_id,
                run_id=self.run_id,
                phase=phase,
                depends_on=self.depends_on if phase == "completed" else None,
            )
        )
