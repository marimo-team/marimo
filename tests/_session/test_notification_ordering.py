# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import queue
import threading
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, Mock

import pytest

from marimo._ast.app import App, InternalApp
from marimo._config.manager import get_default_config_manager
from marimo._messaging.notification import (
    EnvironmentOperation,
    EnvironmentOperationNotification,
    EnvironmentState,
    EnvironmentStateNotification,
    OperationRunning,
)
from marimo._messaging.serde import (
    serialize_kernel_message,
)
from marimo._messaging.types import KernelMessage
from marimo._server.api.endpoints.ws.ws_connection_validator import (
    ConnectionParams,
)
from marimo._server.host.session import SessionEventStream
from marimo._session.consumer import SessionConsumer
from marimo._session.extensions.extensions import (
    NotificationListenerExtension,
    SessionViewExtension,
)
from marimo._session.managers import KernelManagerImpl
from marimo._session.model import ConnectionState, SessionMode
from marimo._session.notebook import AppFileManager
from marimo._session.session import SessionImpl
from marimo._session.state.session_view import SessionView
from marimo._types.ids import ConsumerId, SessionId
from marimo._utils.distributor import QueueDistributor

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def session_and_consumer() -> Iterator[tuple[SessionImpl, Mock]]:
    consumer = Mock(spec=SessionConsumer)
    consumer.notify_decoded.side_effect = lambda raw, _decoded: (
        consumer.notify(raw)
    )
    consumer.consumer_id = ConsumerId("main")
    consumer.connection_state.return_value = ConnectionState.OPEN
    session = SessionImpl(
        session_view=SessionView(),
        initialization_id="notebook.py",
        session_consumer=consumer,
        kernel_manager=Mock(spec=KernelManagerImpl),
        app_file_manager=AppFileManager.from_app(InternalApp(App())),
        config_manager=get_default_config_manager(current_path=None),
        ttl_seconds=None,
        extensions=[SessionViewExtension()],
    )
    try:
        yield session, consumer
    finally:
        session.close()


def _progress(log: str) -> EnvironmentOperationNotification:
    return EnvironmentOperationNotification(
        action="install",
        source="kernel",
        operation_id="install",
        status=OperationRunning(),
        packages={"numpy": "running"},
        logs={"numpy": log},
        log_mode="append",
    )


def _state(log: str) -> EnvironmentState:
    return EnvironmentState(
        restart_required=False,
        operations=[
            EnvironmentOperation(
                action="install",
                operation_id="install",
                status=OperationRunning(),
                packages={"numpy": "running"},
                logs={"numpy": log},
                source="kernel",
            )
        ],
    )


def test_notification_is_retained_before_consumer_receives_it(
    session_and_consumer: tuple[SessionImpl, Mock],
) -> None:
    session, consumer = session_and_consumer
    observed: list[EnvironmentState] = []

    def receive(_message: KernelMessage) -> None:
        observed.append(
            session.get_current_state().get_environment_state("kernel")
        )

    consumer.notify.side_effect = receive
    progress = _progress("Downloading\n")
    session.notify(
        progress,
        from_consumer_id=None,
    )

    assert observed == [_state("Downloading\n")]


async def test_queued_kernel_messages_update_and_deliver_on_session_loop(
    session_and_consumer: tuple[SessionImpl, Mock],
) -> None:
    session, consumer = session_and_consumer
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    delivered = asyncio.Event()
    observed: list[tuple[int, EnvironmentState]] = []

    def receive(_message: KernelMessage) -> None:
        observed.append(
            (
                threading.get_ident(),
                session.get_current_state().get_environment_state("kernel"),
            )
        )
        if len(observed) == 2:
            loop.call_soon_threadsafe(delivered.set)

    consumer.notify.side_effect = receive
    messages: queue.Queue[KernelMessage | None] = queue.Queue()
    queue_manager = Mock(stream_queue=messages)
    listener = NotificationListenerExtension(Mock(), queue_manager)
    listener.on_attach(session, session._event_bus)
    distributor = listener.distributor
    try:
        assert isinstance(distributor, QueueDistributor)
        messages.put(serialize_kernel_message(_progress("Downloading\n")))
        messages.put(serialize_kernel_message(_progress("Installing\n")))
        await asyncio.wait_for(delivered.wait(), timeout=5)
    finally:
        listener.on_detach()
        if (
            isinstance(distributor, QueueDistributor)
            and distributor.thread is not None
        ):
            await asyncio.to_thread(distributor.thread.join, 5)

    assert observed == [
        (loop_thread, _state("Downloading\n")),
        (loop_thread, _state("Downloading\nInstalling\n")),
    ]


async def test_reconnect_snapshot_precedes_a_queued_live_update(
    session_and_consumer: tuple[SessionImpl, Mock],
) -> None:
    session, consumer = session_and_consumer
    session.disconnect_consumer(consumer)
    session.notify(_progress("Before\n"), from_consumer_id=None)
    handler = SessionEventStream(
        connection=MagicMock(),
        notebook=None,
        bridge=MagicMock(),
        kinds=None,
        cursor=None,
        manager=MagicMock(mode=SessionMode.EDIT),
        params=ConnectionParams(
            session_id=SessionId("reconnected"),
            file_key="notebook.py",
            kiosk=False,
            auto_instantiate=False,
        ),
    )
    asyncio.get_running_loop().call_soon(
        lambda: session.notify(_progress("After\n"), from_consumer_id=None)
    )
    handler._reconnect_session(session, replay=False)
    await asyncio.sleep(0)

    messages = []
    while not handler._events.empty():
        messages.append(handler._events.get_nowait().event.data.marimo)
    assert [
        message
        for message in messages
        if isinstance(
            message,
            (EnvironmentStateNotification, EnvironmentOperationNotification),
        )
    ] == [
        EnvironmentStateNotification(
            source="kernel", state=_state("Before\n")
        ),
        EnvironmentStateNotification(
            source="server",
            state=EnvironmentState(restart_required=False, operations=[]),
        ),
        _progress("After\n"),
    ]


def test_queue_can_be_reused_after_its_listener_loop_closes(
    session_and_consumer: tuple[SessionImpl, Mock],
) -> None:
    session, consumer = session_and_consumer
    messages: queue.Queue[KernelMessage | None] = queue.Queue()
    listener = NotificationListenerExtension(
        Mock(), Mock(stream_queue=messages)
    )
    loop = asyncio.new_event_loop()

    async def attach() -> QueueDistributor[KernelMessage]:
        listener.on_attach(session, session._event_bus)
        assert isinstance(listener.distributor, QueueDistributor)
        return listener.distributor

    distributor = loop.run_until_complete(attach())
    loop.close()
    try:
        messages.put(serialize_kernel_message(_progress("Late output\n")))
        # Queue the sentinel after the late message, before detaching, to
        # exercise a callback racing with loop teardown.
        distributor.stop()
        assert distributor.thread is not None
        distributor.thread.join(5)
        assert not distributor.thread.is_alive()
        assert messages.empty()
        consumer.notify.assert_not_called()
    finally:
        listener.on_detach()


def test_retained_cell_output_does_not_change_delivery(
    session_and_consumer: tuple[SessionImpl, Mock],
) -> None:
    from marimo._messaging.cell_output import CellChannel, CellOutput
    from marimo._messaging.notification import CellNotification
    from marimo._types.ids import CellId_t

    session, consumer = session_and_consumer
    first = CellNotification(
        cell_id=CellId_t("cell"),
        status="running",
        console=[
            CellOutput(
                channel=CellChannel.STDOUT, data="first", mimetype="text/plain"
            )
        ],
    )
    session.notify(first, from_consumer_id=None)
    second = CellNotification(
        cell_id=first.cell_id,
        console=[
            CellOutput(
                channel=CellChannel.STDOUT,
                data="second",
                mimetype="text/plain",
            )
        ],
    )
    raw = serialize_kernel_message(second)
    session.notify(raw, from_consumer_id=None)
    delivered_raw, delivered = consumer.notify_decoded.call_args.args
    assert delivered_raw is raw
    assert serialize_kernel_message(delivered) == raw
    assert delivered.status is None
    assert (
        session.session_view.cell_notifications[first.cell_id].status
        == "running"
    )
    assert delivered == second

    # Mutating retained nested output must not mutate messages held by consumers.
    retained = session.session_view.cell_notifications[first.cell_id]
    assert isinstance(retained.console, list)
    retained.console[-1].data = "changed by retention"
    assert serialize_kernel_message(delivered) == raw


@pytest.mark.parametrize("serialized", [False, True])
def test_session_decodes_once_for_all_recipients(
    session_and_consumer: tuple[SessionImpl, Mock], serialized: bool
) -> None:
    from unittest.mock import patch

    from marimo._messaging.serde import _notification_decoder

    session, first = session_and_consumer
    second = Mock(spec=SessionConsumer)
    second.consumer_id = ConsumerId("second")
    second.connection_state.return_value = ConnectionState.OPEN
    session.connect_consumer(second, main=False)
    notification = _progress("Downloading\n")
    raw = serialize_kernel_message(notification)
    decoder = Mock(wraps=_notification_decoder())
    with (
        patch(
            "marimo._messaging.serde._notification_decoder",
            return_value=decoder,
        ),
        patch.object(
            session.session_view,
            "add_notification",
            wraps=session.session_view.add_notification,
        ) as retain,
    ):
        session.notify(
            raw if serialized else notification, from_consumer_id=None
        )

    assert decoder.decode.call_count == int(serialized)
    shared = retain.call_args.args[0]
    assert first.notify_decoded.call_args.args[1] is shared
    assert second.notify_decoded.call_args.args[1] is shared
    assert first.notify.call_args.args[0] == raw
    if serialized:
        assert first.notify.call_args.args[0] is raw
    else:
        assert shared is notification

    second.notify_decoded.reset_mock()
    session.notify(notification, from_consumer_id=second.consumer_id)
    second.notify_decoded.assert_not_called()


@pytest.mark.parametrize("serialized", [False, True])
def test_sql_previews_do_not_change_queued_editor_events(
    session_and_consumer: tuple[SessionImpl, Mock], serialized: bool
) -> None:
    from marimo._core.stream import RoutedEvent
    from marimo._data.models import (
        Database,
        DataSourceConnection,
        DataTable,
        Schema,
    )
    from marimo._messaging.notification import (
        DataSourceConnectionsNotification,
        SQLDatabaseMetadata,
        SQLMetadata,
        SQLSchemaListPreviewNotification,
        SQLTableListPreviewNotification,
        SQLTablePreviewNotification,
    )
    from marimo._server.host.events import MarimoEvent
    from marimo._types.ids import RequestId

    session, _ = session_and_consumer
    handler = SessionEventStream(
        connection=MagicMock(),
        notebook=None,
        bridge=MagicMock(),
        kinds=None,
        cursor=None,
        manager=MagicMock(mode=SessionMode.EDIT),
        params=ConnectionParams(
            session_id=SessionId("sql-editor"),
            file_key="notebook.py",
            kiosk=False,
            auto_instantiate=False,
        ),
    )
    handler.status = ConnectionState.OPEN
    session.connect_consumer(handler, main=False)
    metadata = SQLMetadata(
        connection="connection",
        database="db",
        schema="child",
        schema_path=["parent", "child"],
    )
    table = DataTable(
        name="table",
        source_type="connection",
        source="db",
        columns=[],
        num_rows=10,
        num_columns=0,
        variable_name=None,
    )
    notifications = [
        DataSourceConnectionsNotification(
            connections=[
                DataSourceConnection(
                    source="duckdb",
                    name="connection",
                    dialect="duckdb",
                    display_name="connection",
                    databases=[
                        Database(name="db", dialect="duckdb", schemas=[])
                    ],
                )
            ]
        ),
        SQLSchemaListPreviewNotification(
            request_id=RequestId("schemas"),
            metadata=SQLDatabaseMetadata(
                connection="connection", database="db"
            ),
            schemas=[Schema(name="parent", tables=[])],
        ),
        SQLSchemaListPreviewNotification(
            request_id=RequestId("children"),
            metadata=SQLDatabaseMetadata(
                connection="connection",
                database="db",
                schema_path=["parent"],
            ),
            schemas=[Schema(name="child", tables=[])],
        ),
        SQLTableListPreviewNotification(
            request_id=RequestId("tables"),
            metadata=metadata,
            tables=[table],
        ),
        SQLTablePreviewNotification(
            request_id=RequestId("table"),
            metadata=metadata,
            table=table,
        ),
    ]
    expected = [
        serialize_kernel_message(notification)
        for notification in notifications
    ]
    for notification, raw in zip(notifications, expected, strict=True):
        session.notify(
            raw if serialized else notification, from_consumer_id=None
        )

    database = session.session_view.data_connectors.connections[0].databases[0]
    retained = database.schemas[0].child_schemas[0].tables[0]
    assert retained == table
    retained.num_rows = 20

    actual = []
    while not handler._events.empty():
        event = handler._events.get_nowait()
        assert isinstance(event, RoutedEvent)
        assert isinstance(event.event, MarimoEvent)
        actual.append(serialize_kernel_message(event.event.data.marimo))
    assert actual == expected
