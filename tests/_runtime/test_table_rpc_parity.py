# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from marimo._messaging.notification import (
    FunctionCallResultNotification,
    ModelReplyNotification,
)
from marimo._runtime.commands import (
    InvokeFunctionCommand,
    InvokeModelFunctionCommand,
)
from marimo._runtime.virtual_file.virtual_file import read_virtual_file
from marimo._types.ids import RequestId
from tests._runtime._helpers.session import mocked_kernel_session

if TYPE_CHECKING:
    from tests.conftest import ExecReqProvider


def _resolve_files(value: Any) -> Any:
    # Each invocation allocates fresh URLs, even for identical content.
    if isinstance(value, str) and value.startswith("./@file/"):
        size, filename = value.removeprefix("./@file/").split("-", 1)
        return filename.rsplit(".", 1)[-1], read_virtual_file(
            filename, int(size)
        )
    if isinstance(value, dict):
        return {key: _resolve_files(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve_files(item) for item in value]
    return value


async def test_registered_table_rpcs_match_legacy(
    exec_req: ExecReqProvider,
) -> None:
    pytest.importorskip("pandas")
    cell = exec_req.get(
        "import marimo as mo\n"
        "import pandas as pd\n"
        "t = mo.ui.table(pd.DataFrame({'fruit': ['apple', 'banana']}), initial_selection=[0])\n"
        "t"
    )
    calls: dict[str, dict[str, Any]] = {
        "search": {"page_number": 0, "page_size": 10, "query": "banana"},
        "get_row_ids": {},
        "get_column_summaries": {},
        "get_size_bytes": {},
        "get_export_metadata": {},
        "get_data_url": {},
        "calculate_top_k_rows": {"column": "fruit", "k": 1},
        "preview_column": {"column": "fruit"},
        "download_as": {"format": "csv"},
        "download_geojson": {"format": "geojson"},
    }
    legacy: dict[str, Any] = {}
    for command in (InvokeFunctionCommand, InvokeModelFunctionCommand):
        with mocked_kernel_session() as session:
            await session.kernel.run([cell])
            table = session.kernel.globals["t"]
            for name, args in calls.items():
                session.stream.messages.clear()
                await session.kernel.router.dispatch(
                    command(
                        function_call_id=RequestId(name),
                        namespace=table._id,
                        function_name=name,
                        args=args,
                    )
                )
                [reply] = [
                    msg
                    for msg in session.stream.operations
                    if isinstance(
                        msg,
                        (
                            FunctionCallResultNotification,
                            ModelReplyNotification,
                        ),
                    )
                ]
                if command is InvokeFunctionCommand:
                    assert isinstance(reply, FunctionCallResultNotification)
                    assert reply.status.code == "ok", name
                    legacy[name] = _resolve_files(reply.return_value)
                else:
                    assert isinstance(reply, ModelReplyNotification)
                    assert reply.request_id == name
                    assert reply.message.id == table._id
                    assert _resolve_files(reply.message.payload) == {
                        "contract": "marimo.rpc.v1",
                        "type": "result",
                        "value": legacy[name],
                    }, name
                assert table.value["fruit"].tolist() == ["apple"], name
