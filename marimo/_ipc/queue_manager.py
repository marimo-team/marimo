# Copyright 2026 Marimo. All rights reserved.
"""Queue manager for generic inter-process communication."""

from __future__ import annotations

import dataclasses
import typing

import msgspec

from marimo._ipc.connection import Connection
from marimo._ipc.types import ConnectionInfo
from marimo._messaging.input import InputReply
from marimo._runtime.commands import StopKernelCommand

if typing.TYPE_CHECKING:
    from marimo._messaging.types import KernelMessage
    from marimo._runtime.commands import (
        BatchableCommand,
        CommandMessage,
        OutOfBandCommand,
    )
    from marimo._session.queue import QueueType


@dataclasses.dataclass
class QueueManager:
    """High-level interface for inter-process communication queues.

    Usage:
        # Host side - create and bind
        host_manager, connection_info = QueueManager.create()

        # Kernel side - connect
        kernel_manager = QueueManager.connect(connection_info)

        # Send/receive messages through queues
        host_manager.control_queue.put(request)
        response = kernel_manager.stream_queue.get()
    """

    conn: Connection

    @property
    def control_queue(self) -> QueueType[CommandMessage]:
        """Queue for control requests (execute, interrupt, etc.)."""
        return self.conn.control.queue

    @property
    def set_ui_element_queue(self) -> QueueType[BatchableCommand]:
        """Queue for batchable commands (UI element updates and model commands)."""
        return self.conn.ui_element.queue

    @property
    def completion_queue(self) -> QueueType[OutOfBandCommand]:
        """Queue for off-main-loop commands (completions + breakpoints)."""
        return self.conn.completion.queue

    @property
    def win32_interrupt_queue(self) -> QueueType[bool] | None:
        """Queue for Windows interrupt signals (None on non-Windows)."""
        return (
            self.conn.win32_interrupt.queue
            if self.conn.win32_interrupt
            else None
        )

    @property
    def input_queue(self) -> QueueType[InputReply]:
        """Queue for user input responses."""
        return self.conn.input.queue

    @property
    def stream_queue(self) -> QueueType[KernelMessage]:
        """Queue for kernel output messages."""
        return self.conn.stream.queue

    def close_queues(self) -> None:
        """Close all queues and cleanup resources."""
        self.conn.close()

    def request_kernel_stop(self) -> None:
        """Request shutdown without waiting for a receiver or queue capacity."""
        import zmq

        try:
            self.conn.control.socket.send(
                msgspec.msgpack.encode(StopKernelCommand()),
                flags=zmq.DONTWAIT,
            )
        except zmq.ZMQError:
            # Cleanup must continue even if the control socket failed.
            pass

    @classmethod
    def create(
        cls,
    ) -> tuple[QueueManager, ConnectionInfo]:
        """Create host-side queue manager with all sockets bound.

        Returns:
            Tuple of (QueueManager instance, ConnectionInfo for kernel)
        """
        conn, info = Connection.create()
        return cls(conn=conn), info

    @classmethod
    def connect(
        cls,
        connection_info: ConnectionInfo,
    ) -> QueueManager:
        """Connect to host and create kernel-side queue manager.

        Args:
            connection_info: Connection details from host

        Returns:
            Connected QueueManager instance
        """
        return cls(conn=Connection.connect(connection_info))
