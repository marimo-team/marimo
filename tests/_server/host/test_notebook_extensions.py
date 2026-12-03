# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import msgspec
import pytest
from msgspec import UNSET, UnsetType

from marimo._core import protocol
from marimo._core.errors import Conflict
from marimo._core.stream import ExtensionEvent
from marimo._runtime.commands import StopKernelCommand
from marimo._server.host.bridge import SessionBridge
from marimo._session.model import SessionMode
from tests._core.conftest import names
from tests._server.host.conftest import FakeSession
from tests._server.host.test_host_bridge import prepare

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime
    from pathlib import Path

    from marimo._server.extensions.scope import NotebookScope
    from tests._server.host.conftest import FakeManager


class RuntimeInfo(msgspec.Struct, frozen=True):
    last_runtime_id: protocol.RuntimeId


class RuntimeInfoEvent(ExtensionEvent, frozen=True, tag="marimo.runtime_info"):
    data: RuntimeInfo


def event(
    record: RuntimeInfo,
    *,
    request_id: str | UnsetType = UNSET,
    time: datetime | UnsetType = UNSET,
) -> RuntimeInfoEvent:
    del request_id, time
    return RuntimeInfoEvent(record)


@pytest.mark.parametrize("remove", [True, False], ids=["remove", "shutdown"])
async def test_a_notebook_extension_outlives_its_session(
    manager: FakeManager, tmp_path: Path, remove: bool
) -> None:
    prepare(manager, tmp_path, "a.py")
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    (notebook,) = bridge.host.notebooks.values()
    notebook_id = notebook.id
    extensions = await bridge.extensions(notebook_id)
    lifetime: list[str] = []

    @contextmanager
    def runtime_info(
        scope: NotebookScope[RuntimeInfo],
    ) -> Iterator[NotebookScope[RuntimeInfo]]:
        @contextmanager
        def bind(runtime_id: protocol.RuntimeId) -> Iterator[None]:
            scope.put(RuntimeInfo(runtime_id))
            lifetime.append("attach")
            try:
                yield
            finally:
                lifetime.append("detach")

        with scope.runtime.while_ready(bind):
            lifetime.append("open")
            try:
                yield scope
            finally:
                lifetime.append("close")

    scope = extensions.install(runtime_info, event, modes=(SessionMode.EDIT,))
    assert scope is not None
    with pytest.raises(Conflict):
        scope.runtime.send(StopKernelCommand())
    session = FakeSession(str(tmp_path / "a.py"))
    await bridge.bind(notebook_id, session)  # type: ignore[arg-type]
    first = scope.record
    assert first is not None
    scope.runtime.send(StopKernelCommand())
    assert session.commands[-1] == StopKernelCommand()
    session.close()
    assert scope.record == first
    reset = bridge.initial_events(
        "expired", {"marimo.runtime_info"}, notebook_id=notebook_id
    )
    assert names(reset) == ["reset", "marimo.runtime_info", "ready"]
    assert reset[1].event == event(first)

    replacement = FakeSession(str(tmp_path / "a.py"))
    await bridge.bind(notebook_id, replacement)  # type: ignore[arg-type]
    second = scope.record
    assert second is not None
    assert second != first
    if remove:
        bridge.index.forget(notebook_id)
    bridge.close()
    assert lifetime == [
        "open",
        "attach",
        "detach",
        "attach",
        "detach",
        "close",
    ]


@pytest.mark.parametrize("fail_on", ["attach", "detach"])
async def test_binding_failure_releases_the_session(
    manager: FakeManager, tmp_path: Path, fail_on: str
) -> None:
    prepare(manager, tmp_path, "a.py")
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    (notebook,) = bridge.host.notebooks.values()
    extensions = await bridge.extensions(notebook.id)
    detached: list[protocol.RuntimeId] = []

    @contextmanager
    def track_detach(
        scope: NotebookScope[RuntimeInfo],
    ) -> Iterator[NotebookScope[RuntimeInfo]]:
        @contextmanager
        def bind(runtime_id: protocol.RuntimeId) -> Iterator[None]:
            try:
                yield
            finally:
                detached.append(runtime_id)

        with scope.runtime.while_ready(bind):
            yield scope

    @contextmanager
    def faulty(
        scope: NotebookScope[RuntimeInfo],
    ) -> Iterator[None]:
        @contextmanager
        def bind(_: protocol.RuntimeId) -> Iterator[None]:
            if fail_on == "attach":
                raise RuntimeError("attach failed")
            try:
                yield
            finally:
                if fail_on == "detach":
                    raise RuntimeError("detach failed")

        with scope.runtime.while_ready(bind):
            yield

    healthy = extensions.install(track_detach, event, modes=(SessionMode.EDIT,))
    extensions.install(faulty, event, modes=(SessionMode.EDIT,))
    assert healthy is not None
    session = FakeSession(str(tmp_path / "a.py"))
    loaded = await bridge.bind(notebook.id, session)  # type: ignore[arg-type]
    if fail_on == "detach":
        session.close()

    assert loaded.runtime is not None
    assert isinstance(loaded.runtime.state, protocol.RuntimeEnded)
    assert session.app_file_manager.on_config_changed is None
    assert session.app_file_manager.on_persisted is None
    assert detached == [loaded.runtime.id]
    with pytest.raises(Conflict):
        healthy.runtime.send(StopKernelCommand())

    fail_on = ""
    replacement = FakeSession(str(tmp_path / "a.py"))
    await bridge.bind(notebook.id, replacement)  # type: ignore[arg-type]
    healthy.runtime.send(StopKernelCommand())
    assert replacement.commands[-1] == StopKernelCommand()
    replacement.close()
    bridge.close()


async def test_shutdown_closes_other_notebooks_after_a_factory_raises(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py", "b.py")
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    closed: list[protocol.NotebookId] = []

    @contextmanager
    def factory(scope: NotebookScope[RuntimeInfo]) -> Iterator[None]:
        try:
            yield
        finally:
            closed.append(scope.notebook.id)
            if len(closed) == 1:
                raise RuntimeError("close failed")

    for notebook in bridge.host.notebooks.values():
        extensions = await bridge.extensions(notebook.id)
        extensions.install(factory, event, modes=(SessionMode.EDIT,))

    bridge.close()
    assert closed == list(bridge.host.notebooks)
