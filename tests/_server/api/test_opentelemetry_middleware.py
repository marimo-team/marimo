# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.responses import PlainTextResponse, StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient

if TYPE_CHECKING:
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )
    from opentelemetry.trace import Span
    from starlette.requests import Request
    from starlette.types import Message, Receive, Scope, Send

    from marimo._runtime.runtime import Kernel


TRACE_ID = 0x0AF7651916CD43DD8448EB211C80319C
SPAN_ID = 0xB7AD6B7169203331
TRACEPARENT = f"00-{TRACE_ID:032x}-{SPAN_ID:016x}-01"


@pytest.fixture
def exporter(monkeypatch: pytest.MonkeyPatch) -> InMemorySpanExporter:
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from marimo import _tracer
    from marimo._server.api import middleware

    exporter = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)
    monkeypatch.setattr(_tracer, "_TRACING_AVAILABLE", True)
    monkeypatch.setattr(
        middleware, "server_tracer", trace.get_tracer("marimo.server")
    )
    return exporter


def _make_app() -> Starlette:
    """Build a minimal Starlette app with OpenTelemetryMiddleware."""
    from marimo._server.api.middleware import OpenTelemetryMiddleware

    async def homepage(request: Request) -> PlainTextResponse:  # noqa: ARG001
        return PlainTextResponse("ok")

    app = Starlette(routes=[Route("/", homepage)])

    app.add_middleware(OpenTelemetryMiddleware)

    return app


@pytest.mark.requires("opentelemetry")
class TestOpenTelemetryMiddleware:
    def test_extracts_traceparent_creates_child_span(
        self, exporter: InMemorySpanExporter
    ) -> None:
        from opentelemetry import trace
        from opentelemetry.trace import TraceFlags

        response = TestClient(_make_app()).get(
            "/", headers={"traceparent": TRACEPARENT}
        )

        assert response.status_code == 200
        (span,) = exporter.get_finished_spans()
        assert span.name == "GET /"
        assert span.kind == trace.SpanKind.SERVER

        span_context = span.parent
        assert span_context is not None
        assert span_context.trace_id == TRACE_ID
        assert span_context.span_id == SPAN_ID
        assert span_context.trace_flags == TraceFlags(1)

    @pytest.mark.parametrize(
        ("remote_parent", "keys"),
        [(False, "workflow, tenant"), (True, "workflow"), (False, "")],
    )
    async def test_embedded_request_reaches_kernel(
        self,
        exporter: InMemorySpanExporter,
        k: Kernel,
        monkeypatch: pytest.MonkeyPatch,
        remote_parent: bool,
        keys: str,
    ) -> None:
        from queue import Queue

        import msgspec
        from opentelemetry import baggage, context, trace

        from marimo import _tracer
        from marimo._runtime.commands import (
            CommandMessage,
            InvokeFunctionCommand,
        )
        from marimo._server.api.middleware import OpenTelemetryMiddleware
        from marimo._session.queue import route_control_request
        from marimo._types.ids import RequestId

        monkeypatch.setenv("MARIMO_TRACING_BAGGAGE_KEYS", keys)
        _tracer._configure_baggage(trace.get_tracer_provider())
        control: Queue[CommandMessage] = Queue()
        command = InvokeFunctionCommand(
            function_call_id=RequestId("id"),
            namespace="test",
            function_name="f",
            args={},
        )

        async def endpoint(_request: Request) -> PlainTextResponse:
            route_control_request(command, control, Queue(), Queue())
            return PlainTextResponse("ok")

        async def handler(_command: InvokeFunctionCommand) -> None:
            with trace.get_tracer("marimo.kernel").start_as_current_span(
                "kernel"
            ):
                assert baggage.get_baggage("workflow") == "abc"

        k.router.register(InvokeFunctionCommand, handler)
        app = Starlette(routes=[Route("/", endpoint)])
        app.add_middleware(OpenTelemetryMiddleware)
        headers = {"traceparent": TRACEPARENT} if remote_parent else {}
        token = context.attach(
            baggage.set_baggage(
                "workflow", "abc", baggage.set_baggage("other", "private")
            )
        )
        try:
            with (
                trace.get_tracer("host").start_as_current_span("host"),
                TestClient(app) as client,
            ):
                assert client.get("/", headers=headers).status_code == 200
        finally:
            context.detach(token)

        # Dispatch after the host span has ended, across the IPC codec.
        assert command.trace_context is msgspec.UNSET
        payload = msgspec.msgpack.encode(control.get_nowait())
        await k.handle_message(
            msgspec.msgpack.decode(payload, type=CommandMessage)
        )
        assert baggage.get_baggage("workflow") is None
        request_span, host, kernel = exporter.get_finished_spans()
        assert request_span.parent.span_id == host.context.span_id
        assert kernel.parent.span_id == request_span.context.span_id
        assert kernel.context.trace_id == host.context.trace_id
        assert kernel.attributes == (
            {"baggage.workflow": "abc"} if keys else {}
        )
        assert "baggage.workflow" not in request_span.attributes
        assert not host.attributes

    def test_extraction_failure_still_serves_request(
        self, exporter: InMemorySpanExporter
    ) -> None:
        with (
            patch(
                "opentelemetry.propagate.extract",
                side_effect=ValueError("bad carrier"),
            ),
            TestClient(_make_app()) as client,
        ):
            response = client.get("/", headers={"traceparent": "broken"})

        assert response.text == "ok"
        (span,) = exporter.get_finished_spans()
        assert span.parent is None

    def test_root_span_when_no_traceparent(
        self, exporter: InMemorySpanExporter
    ) -> None:
        response = TestClient(_make_app()).get("/")

        assert response.status_code == 200
        (span,) = exporter.get_finished_spans()
        assert span.parent is None

    def test_noop_when_tracing_disabled(
        self, exporter: InMemorySpanExporter
    ) -> None:
        with patch("marimo._tracer._TRACING_AVAILABLE", False):
            response = TestClient(_make_app()).get("/")

        assert response.status_code == 200
        assert not exporter.get_finished_spans()

    def test_span_records_status_code(
        self, exporter: InMemorySpanExporter
    ) -> None:
        TestClient(_make_app()).get("/")

        (span,) = exporter.get_finished_spans()
        attrs = dict(span.attributes or {})
        assert attrs["http.status_code"] == 200
        assert attrs["http.method"] == "GET"
        assert attrs["http.target"] == "/"

    @pytest.mark.parametrize("async_background", [False, True])
    def test_request_span_outlives_response_background_task(
        self, exporter: InMemorySpanExporter, async_background: bool
    ) -> None:
        from opentelemetry import trace

        from marimo._server.api.middleware import OpenTelemetryMiddleware

        request_span: Span = trace.INVALID_SPAN

        def background_work() -> None:
            assert request_span.is_recording()
            assert trace.get_current_span() is request_span
            assert not exporter.get_finished_spans()
            with trace.get_tracer("background").start_as_current_span(
                "background-task"
            ):
                request_span.set_attribute("background.completed", True)

        async def async_background_work() -> None:
            await asyncio.sleep(0)
            background_work()

        async def endpoint(request: Request) -> StreamingResponse:
            del request
            nonlocal request_span
            request_span = trace.get_current_span()
            background = BackgroundTask(background_work)
            if async_background:
                background = BackgroundTask(async_background_work)
            return StreamingResponse(
                iter([b"response"]), background=background
            )

        app = Starlette(routes=[Route("/", endpoint)])
        app.add_middleware(OpenTelemetryMiddleware)
        response = TestClient(app).get("/")

        assert response.status_code == 200
        assert response.content == b"response"
        assert not request_span.is_recording()
        assert [span.name for span in exporter.get_finished_spans()] == [
            "background-task",
            "GET /",
        ]
        child, parent = exporter.get_finished_spans()
        assert child.parent == parent.context
        assert dict(parent.attributes or {}) == {
            "http.method": "GET",
            "http.target": "/",
            "http.status_code": 200,
            "background.completed": True,
        }
        assert (
            parent.start_time
            <= child.start_time
            <= child.end_time
            <= parent.end_time
        )

    @pytest.mark.parametrize(
        "error_type", [RuntimeError, asyncio.CancelledError]
    )
    async def test_span_ends_when_stream_is_interrupted(
        self, exporter: InMemorySpanExporter, error_type: type[BaseException]
    ) -> None:
        from opentelemetry import trace
        from opentelemetry.trace import StatusCode

        from marimo._server.api.middleware import OpenTelemetryMiddleware

        request_span: Span = trace.INVALID_SPAN
        messages: list[Message] = []

        async def app(scope: Scope, receive: Receive, send: Send) -> None:
            del scope, receive
            nonlocal request_span
            request_span = trace.get_current_span()
            await send(
                {"type": "http.response.start", "status": 200, "headers": []}
            )
            await send(
                {
                    "type": "http.response.body",
                    "body": b"partial",
                    "more_body": True,
                }
            )
            assert request_span.is_recording()
            raise error_type("stream interrupted")

        async def receive() -> Message:
            pytest.fail("The tracing middleware must not consume the request")

        async def send(message: Message) -> None:
            messages.append(message)

        scope: Scope = {
            "type": "http",
            "method": "GET",
            "scheme": "http",
            "path": "/stream",
            "query_string": b"",
            "headers": [],
        }
        with pytest.raises(error_type, match="stream interrupted"):
            await OpenTelemetryMiddleware(app)(scope, receive, send)

        assert len(messages) == 2
        assert not request_span.is_recording()
        assert trace.get_current_span() is trace.INVALID_SPAN
        (span,) = exporter.get_finished_spans()
        assert span.context == request_span.get_span_context()
        assert dict(span.attributes or {}) == {
            "http.method": "GET",
            "http.target": "/stream",
            "http.status_code": 200,
        }
        if error_type is RuntimeError:
            assert span.status.status_code == StatusCode.ERROR
            assert any(event.name == "exception" for event in span.events)

    @pytest.mark.parametrize("scope_type", ["websocket", "lifespan"])
    async def test_non_http_scopes_pass_through(
        self, exporter: InMemorySpanExporter, scope_type: str
    ) -> None:
        from marimo._server.api.middleware import OpenTelemetryMiddleware

        scope: Scope = {"type": scope_type}
        calls: list[Scope] = []

        async def app(
            received_scope: Scope, receive: Receive, send: Send
        ) -> None:
            assert received_scope is scope
            assert receive is expected_receive
            assert send is expected_send
            calls.append(received_scope)

        async def expected_receive() -> Message:
            pytest.fail("The tracing middleware must not consume messages")

        async def expected_send(message: Message) -> None:
            del message
            pytest.fail("The tracing middleware must not send messages")

        await OpenTelemetryMiddleware(app)(
            scope, expected_receive, expected_send
        )

        assert calls == [scope]
        assert not exporter.get_finished_spans()


@pytest.mark.requires("opentelemetry")
class TestTracePropagationThroughRealApp:
    @pytest.mark.parametrize("remote_parent", [True, False])
    def test_mcp_request(
        self, exporter: InMemorySpanExporter, remote_parent: bool
    ) -> None:
        pytest.importorskip("mcp")
        from opentelemetry.trace import TraceFlags

        from marimo._mcp.setup import setup_mcp_server
        from marimo._server.main import create_starlette_app
        from tests._server.mocks import get_mock_session_manager

        app = create_starlette_app(
            base_url="", enable_auth=False, skew_protection=False
        )
        app.state.session_manager = get_mock_session_manager()
        setup_mcp_server(app, "tools")

        headers = {"traceparent": TRACEPARENT} if remote_parent else {}
        client = TestClient(app, raise_server_exceptions=False)
        client.get("/mcp/server", headers=headers)

        spans = [s for s in exporter.get_finished_spans() if "/mcp" in s.name]
        assert spans
        parent = spans[0].parent
        if remote_parent:
            assert parent is not None
            assert parent.trace_id == TRACE_ID
            assert parent.span_id == SPAN_ID
            assert parent.trace_flags == TraceFlags(1)
        else:
            assert parent is None
