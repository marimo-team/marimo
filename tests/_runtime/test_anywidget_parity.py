# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import base64
from typing import TYPE_CHECKING

import pytest

from marimo._runtime.commands import (
    ModelCommand,
    ModelUpdateMessage,
    UpdateModelCommand,
)
from marimo._session.model import SessionMode
from marimo._types.ids import UIElementId
from tests._runtime._helpers.session import mocked_kernel_session

if TYPE_CHECKING:
    from tests.conftest import ExecReqProvider


@pytest.mark.parametrize("mode", [SessionMode.EDIT, SessionMode.RUN])
async def test_widget_and_dependent_see_same_updates(
    mode: SessionMode, exec_req: ExecReqProvider
) -> None:
    pytest.importorskip("anywidget")
    with mocked_kernel_session(mode=mode) as session:
        await session.kernel.run(
            [
                exec_req.get("""
                import anywidget
                import marimo as mo
                import traitlets

                class Counter(anywidget.AnyWidget):
                    _esm = "export default {}"
                    count = traitlets.Int().tag(sync=True)
                    blob = traitlets.Bytes(b"abc").tag(sync=True)

                counter = mo.ui.anywidget(Counter())
                observed = []
            """),
                exec_req.get("observed.append((counter.count, counter.blob))"),
            ]
        )
        widget = session.kernel.globals["counter"]
        model_id = widget.widget.model_id
        for count, payload in [(1, b"\x00\xff"), (2, b"\xff\x00")]:
            if mode == SessionMode.EDIT:
                command = UpdateModelCommand(
                    model_id=UIElementId(model_id),
                    state={
                        "count": count,
                        "blob": None,
                        "buffer_paths": [["blob"]],
                        "buffers": [base64.b64encode(payload).decode()],
                    },
                    request_id=str(count),
                )
                await session.kernel.router.dispatch(command)
            else:
                await session.kernel.router.dispatch(
                    ModelCommand(
                        model_id=model_id,
                        message=ModelUpdateMessage(
                            state={"count": count, "blob": None},
                            buffer_paths=[["blob"]],
                        ),
                        buffers=[payload],
                    )
                )
            assert widget.value["blob"] == payload
        assert session.kernel.globals["observed"] == [
            (0, b"abc"),
            (1, b"\x00\xff"),
            (2, b"\xff\x00"),
        ]
