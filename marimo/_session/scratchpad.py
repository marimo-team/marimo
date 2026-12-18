# Copyright 2026 Marimo. All rights reserved.
"""Track scratchpad cancellation across the lifetime of a session."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from marimo import _loggers
from marimo._messaging.notification import (
    CompletedRunNotification,
    ExecutionNotification,
)
from marimo._messaging.serde import deserialize_kernel_message
from marimo._runtime.commands import CancelRunCommand
from marimo._runtime.scratch import SCRATCH_CELL_ID
from marimo._session.extensions.types import EventAwareExtension
from marimo._session.types import KernelState

if TYPE_CHECKING:
    from marimo._messaging.notification import NotificationMessage
    from marimo._messaging.types import KernelMessage
    from marimo._session.session import Session

LOGGER = _loggers.marimo_logger()
Caller = Literal["pair", "sidebar", "mcp"]


@dataclass
class _Run:
    caller: Caller
    pid: int | None
    running: bool = False
    cancelled: bool = False


class ScratchpadRuns(EventAwareExtension):
    """A cancellation can race with dequeue and outlive the response."""

    def __init__(self) -> None:
        super().__init__()
        self._runs: dict[str, _Run] = {}

    def on_detach(self) -> None:
        self._runs.clear()
        super().on_detach()

    def track(self, run_id: str, caller: Caller) -> None:
        self._runs[run_id] = _Run(caller, self.session.kernel_pid())

    def discard(self, run_id: str) -> None:
        self._runs.pop(run_id, None)

    def on_notification_sent(
        self, session: Session, notification: KernelMessage
    ) -> None:
        if self._runs:
            self.on_notification_decoded(
                session, notification, deserialize_kernel_message(notification)
            )

    def on_notification_decoded(
        self, session: Session, raw: KernelMessage, msg: NotificationMessage
    ) -> None:
        del raw
        if session is not self._session or not isinstance(
            msg, (CompletedRunNotification, ExecutionNotification)
        ):
            return
        if msg.run_id is None or (run := self._runs.get(msg.run_id)) is None:
            return
        if isinstance(msg, CompletedRunNotification):
            self.discard(msg.run_id)
            if run.cancelled:
                LOGGER.info(
                    "After %s scratchpad cancellation request, run finished: %s",
                    run.caller,
                    msg.outcome,
                )
        elif (
            msg.cell_id == SCRATCH_CELL_ID
            and msg.phase == "running"
            and not run.running
        ):
            run.running = True
            if run.cancelled:
                self._cancel_running(msg.run_id, run)

    def cancel(self, run_id: str, reason: str) -> None:
        run = self._runs.get(run_id)
        if run is None or run.cancelled:
            return
        run.cancelled = True
        LOGGER.info(
            "Cancelling %s scratchpad (%s, observed running=%s), outcome unknown",
            run.caller,
            reason,
            run.running,
        )
        if run.running:
            self._cancel_running(run_id, run)
            return
        # Older IPC kernels may still start the run. Observe its start
        # without sending a command they cannot decode.
        if not self.session.supports_scratchpad_cancellation:
            return
        try:
            self.session.put_control_request(
                CancelRunCommand(run_id=run_id),
                from_consumer_id=None,
                require_queue=True,
            )
        except Exception:
            # The original command may still start.
            LOGGER.exception("Failed to cancel queued scratchpad")

    def _cancel_running(self, run_id: str, run: _Run) -> None:
        if run.caller not in ("pair", "sidebar"):
            # Only these callers opt in to a process-wide interrupt.
            self.discard(run_id)
            return
        # Let completions from the same batch run first. A later batch
        # can still race a process-wide interrupt.
        asyncio.get_running_loop().call_soon(self._interrupt, run_id)

    def _interrupt(self, run_id: str) -> None:
        run = self._runs.pop(run_id, None)
        if run is None:
            return
        if (
            self.session.kernel_state() == KernelState.RUNNING
            and self.session.kernel_pid() == run.pid
        ):
            LOGGER.info("Interrupting cancelled %s scratchpad", run.caller)
            self.session.try_interrupt()
