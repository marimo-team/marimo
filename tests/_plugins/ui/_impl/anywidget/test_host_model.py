# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from marimo._core import protocol
from marimo._messaging.notification import (
    ModelClosedNotification,
    ModelOutcomeNotification,
    ModelReportedNotification,
)
from marimo._runtime.commands import UpdateModelCommand
from marimo._types.ids import UIElementId
from tests._runtime._helpers.session import mocked_kernel_session

if TYPE_CHECKING:
    from tests.conftest import ExecReqProvider


async def test_sync_traits_and_reactivity(exec_req: ExecReqProvider) -> None:
    pytest.importorskip("anywidget")
    with mocked_kernel_session() as session:
        cell = exec_req.get(
            """
            import marimo as mo
            import anywidget
            import traitlets

            class Counter(anywidget.AnyWidget):
                _esm = "export default {}"
                _css = "button { color: red; }"
                count = traitlets.Int(1).tag(sync=True)
                items = traitlets.Dict({"initial": b"abc"}).tag(sync=True)
                sample = traitlets.Bytes(b"initial").tag(sync=True)

            widget = mo.ui.anywidget(Counter())
            """
        )
        await session.kernel.run(
            [cell, exec_req.get("observed = widget.value")]
        )
        widget = session.kernel.globals["widget"]
        model_id = widget.widget.model_id
        assert f"object-id='{model_id}'" in widget.text
        [opened] = [
            n.model
            for n in session.stream.operations
            if isinstance(n, ModelReportedNotification)
            and n.model.id == model_id
        ]
        assert opened.state["count"] == 1
        assert opened.state["sample"] is None
        assert opened.config["esm"]["hash"] == widget.widget.comm.esm_spec.hash

        async def update(patch: dict[str, Any]) -> protocol.ModelUpdate:
            session.stream.messages.clear()
            await session.kernel.update_model(
                UpdateModelCommand(UIElementId(model_id), patch, "client")
            )
            [result] = [
                n
                for n in session.stream.operations
                if isinstance(
                    n, (ModelReportedNotification, ModelOutcomeNotification)
                )
                and (
                    not isinstance(n, ModelReportedNotification)
                    or n.model.id == model_id
                )
            ]
            assert isinstance(result, ModelOutcomeNotification)
            assert result.request_id == "client"
            return result.update

        result = await update({"count": 2})
        assert result.state == {"count": 2}
        assert session.kernel.globals["observed"]["count"] == 2
        result = await update(
            {
                "items": {},
                "buffer_paths": [["items", "x"]],
                "buffers": ["AP8="],
            }
        )
        assert result.outcome == "applied"
        assert widget.items == {"x": b"\x00\xff"}
        assert dict(
            zip(
                map(tuple, result.state["buffer_paths"]),
                result.state["buffers"],
                strict=True,
            )
        ) == {("items", "x"): "AP8=", ("sample",): "aW5pdGlhbA=="}
        observed = session.kernel.globals["observed"]
        invalid: list[dict[str, Any]] = [
            {"items": {}, "count": "invalid"},
            {"count": 3, "_css": "bad"},
            {"buffer_paths": [["_esm"]], "buffers": ["AP8="]},
            {"items": {}, "buffer_paths": [["items", "x"]], "buffers": []},
            {"undeclared": True},
        ]
        for patch in invalid:
            assert (await update(patch)).outcome == "failed"
            assert session.kernel.globals["observed"] is observed
            assert widget.count == 2
            assert widget.items == {"x": b"\x00\xff"}

        session.stream.messages.clear()
        widget.widget.count = 3
        widget.widget._esm = "export default { initialize() {} }"
        widget.widget.close()
        events = [
            n
            for n in session.stream.operations
            if isinstance(
                n,
                (
                    ModelReportedNotification,
                    ModelOutcomeNotification,
                    ModelClosedNotification,
                ),
            )
        ]
        change, reload, close = events
        assert isinstance(change, ModelOutcomeNotification)
        assert change.request_id is None
        assert change.update.state == {"count": 3}
        assert isinstance(reload, ModelReportedNotification)
        assert reload.model.config != opened.config
        assert reload.model.state["count"] == 3
        assert close == ModelClosedNotification(model_id)


async def test_descriptor_update_reads_back_and_rolls_back(
    exec_req: ExecReqProvider,
) -> None:
    pytest.importorskip("anywidget")
    with mocked_kernel_session() as session:
        await session.kernel.run(
            [
                exec_req.get(
                    """
            from anywidget._descriptor import MimeBundleDescriptor
            from dataclasses import dataclass

            @dataclass
            class Pair:
                first: int = 1
                second: int = 2
                _repr_mimebundle_ = MimeBundleDescriptor(autodetect_observer=False)

                def _set_anywidget_state(self, state):
                    for key, value in state.items():
                        if not isinstance(value, int):
                            raise ValueError("expected an integer")
                        setattr(self, key, value)

            pair = Pair()
            pair
            """
                )
            ]
        )
        records = [
            event.model
            for event in session.stream.operations
            if isinstance(event, ModelReportedNotification)
        ]
        [record] = [r for r in records if "first" in r.state]
        pair = session.kernel.globals["pair"]
        writes: list[tuple[dict[str, Any], str]] = [
            ({"first": 3}, "applied"),
            ({"first": 4, "second": "invalid"}, "failed"),
        ]
        for patch, expected in writes:
            session.stream.messages.clear()
            await session.kernel.update_model(
                UpdateModelCommand(UIElementId(record.id), patch, "client")
            )
            [outcome] = [
                n
                for n in session.stream.operations
                if isinstance(n, ModelOutcomeNotification)
            ]
            assert outcome.update.outcome == expected
            assert outcome.update.state["first"] == 3
            assert (pair.first, pair.second) == (3, 2)


async def test_composite_clone_uses_legacy_comm(
    exec_req: ExecReqProvider,
) -> None:
    pytest.importorskip("anywidget")
    with mocked_kernel_session() as session:
        await session.kernel.run(
            [
                exec_req.get(
                    """
            import marimo as mo
            import anywidget

            class Copyable(anywidget.AnyWidget):
                _esm = "export default {}"

                def __deepcopy__(self, memo):
                    return Copyable()

            original = mo.ui.anywidget(Copyable())
            group = mo.ui.array([original])
            """
                )
            ]
        )
        source = session.kernel.globals["original"]
        [child] = session.kernel.globals["group"].elements
        assert source.widget.comm.host_model is not None
        assert child.widget.comm.host_model is None
        assert "data-host-model" not in child.text
