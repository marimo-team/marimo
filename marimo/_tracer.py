# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import os
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast

from marimo import _loggers
from marimo._config.settings import GLOBAL_SETTINGS
from marimo._dependencies.dependencies import DependencyManager
from marimo._utils.config.config import ConfigReader
from marimo._utils.platform import is_pyodide

LOGGER = _loggers.marimo_logger()

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from pathlib import Path
    from typing import Self

    from opentelemetry import trace
    from opentelemetry.context import Context
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import ReadableSpan, Span
    from opentelemetry.sdk.trace.export import SpanExporter

_F = TypeVar("_F", bound="Callable[..., Any]")


class MockSpan:
    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        del args

    @contextmanager
    def as_current_span(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        yield self

    @contextmanager
    def set_attribute(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        yield

    @contextmanager
    def set_status(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        yield

    @contextmanager
    def update_name(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        yield

    @contextmanager
    def end(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        yield

    @contextmanager
    def add_event(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        yield

    @contextmanager
    def add_link(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        yield

    @contextmanager
    def set_attributes(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        yield

    @contextmanager
    def record_exception(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        yield


class _MockSpanContext:
    """No-op span usable both as a context manager and as a decorator."""

    def __enter__(self) -> MockSpan:
        return MockSpan()

    def __exit__(self, *args: object) -> None:
        del args

    def __call__(self, func: _F) -> _F:
        # Return `func` itself so disabled tracing costs nothing per call.
        return func


class MockTracer:
    def start_span(self, *args: Any, **kwargs: Any) -> MockSpan:
        del args, kwargs
        return MockSpan()

    def start_as_current_span(
        self, *args: Any, **kwargs: Any
    ) -> _MockSpanContext:
        del args, kwargs
        return _MockSpanContext()


_KERNEL_TRACER_NAME = "marimo.kernel"
TRACE_FILENAME = os.path.join("traces", "spans.jsonl")
OTLPProtocol = Literal["grpc", "http/protobuf"]
# OTEL SDK default when service.name is unset (Resource.create in
# opentelemetry.sdk.resources). May be suffixed with :<executable>.
_OTEL_DEFAULT_SERVICE_NAME = "unknown_service"


def _is_otel_sdk_default_service_name(service_name: str) -> bool:
    # SDK uses "unknown_service" or "unknown_service:<executable>" only.
    return (
        service_name == _OTEL_DEFAULT_SERVICE_NAME
        or service_name.startswith(f"{_OTEL_DEFAULT_SERVICE_NAME}:")
    )


def _otlp_protocol() -> OTLPProtocol | None:
    if not (
        os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
        or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    ):
        return None

    raw = (
        os.environ.get("OTEL_EXPORTER_OTLP_TRACES_PROTOCOL")
        or os.environ.get("OTEL_EXPORTER_OTLP_PROTOCOL")
        or ""
    )
    protocol = raw.strip().lower() or "http/protobuf"
    if protocol in ("grpc", "http/protobuf"):
        return cast(OTLPProtocol, protocol)

    LOGGER.warning(
        "Unsupported OTLP protocol %r; expected 'grpc' or "
        "'http/protobuf'. Falling back to file export.",
        protocol,
    )
    return None


def _tracer_resource() -> Resource:
    """Build the OpenTelemetry resource from standard OTEL env vars."""
    from opentelemetry.sdk.resources import Resource

    # Resource.create() reads OTEL_SERVICE_NAME and OTEL_RESOURCE_ATTRIBUTES
    # Default to marimo when unset.
    resource = Resource.create()
    service_name = resource.attributes.get("service.name")
    if not isinstance(service_name, str) or _is_otel_sdk_default_service_name(
        service_name
    ):
        resource = resource.merge(Resource({"service.name": "marimo"}))
    return resource


def _configure_baggage(provider: trace.TracerProvider) -> None:
    raw_keys = os.environ.get("MARIMO_TRACING_BAGGAGE_KEYS", "")
    keys = {key.strip() for key in raw_keys.split(",") if key.strip()}
    if not keys:
        return

    try:
        from opentelemetry import baggage
        from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
    except ImportError:
        LOGGER.warning("Install marimo[otel] to enable baggage attributes")
        return

    if not isinstance(provider, TracerProvider):
        LOGGER.warning(
            "Baggage attributes require an OpenTelemetry SDK TracerProvider"
        )
        return

    class KernelBaggageProcessor(SpanProcessor):
        def on_start(
            self, span: Span, parent_context: Context | None = None
        ) -> None:
            scope = span.instrumentation_scope
            if scope is None or scope.name != _KERNEL_TRACER_NAME:
                return
            for key in keys:
                value = baggage.get_baggage(key, context=parent_context)
                if isinstance(value, str):
                    span.set_attribute(f"baggage.{key}", value)

    provider.add_span_processor(KernelBaggageProcessor())


def _file_exporter() -> SpanExporter:
    from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

    class FileExporter(SpanExporter):
        def __init__(self, file_path: Path) -> None:
            self.file_path = file_path
            self.file_path.write_bytes(b"")

        def export(
            self,
            spans: Sequence[ReadableSpan],
        ) -> SpanExportResult:
            try:
                with self.file_path.open("a", encoding="utf-8") as f:
                    for span in spans:
                        f.write(span.to_json(cast(Any, None)))
                        f.write("\n")
                return SpanExportResult.SUCCESS
            except Exception:
                LOGGER.exception("Failed to write trace spans")
                return SpanExportResult.FAILURE

        def shutdown(self) -> None:
            pass

    filepath = ConfigReader.for_filename(TRACE_FILENAME).filepath
    filepath.parent.mkdir(parents=True, exist_ok=True)
    LOGGER.debug("OTel tracer: file export to %s", filepath)
    return FileExporter(filepath)


def _create_exporter() -> SpanExporter:
    protocol = _otlp_protocol()
    if protocol is None:
        return _file_exporter()

    exporter: type[SpanExporter]
    try:
        if protocol == "grpc":
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
                OTLPSpanExporter as GrpcExporter,
            )

            exporter = GrpcExporter
        else:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter as HttpExporter,
            )

            exporter = HttpExporter
    except ImportError:
        LOGGER.warning(
            "OTLP exporter for %s unavailable. Install marimo[otel] for "
            "OTLP export. Falling back to file export.",
            protocol,
        )
        return _file_exporter()

    LOGGER.debug("OTel tracer: OTLP export via %s", protocol)
    return exporter()


def _set_tracer_provider() -> None:
    from opentelemetry import trace

    provider = trace.get_tracer_provider()
    if isinstance(provider, trace.ProxyTracerProvider):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider(resource=_tracer_resource())
        provider.add_span_processor(BatchSpanProcessor(_create_exporter()))
        trace.set_tracer_provider(provider)

    _configure_baggage(provider)
    _instrument_ai(provider)


def _instrument_ai(provider: trace.TracerProvider) -> None:
    """Current AI integrations use pydantic_ai, so we instrument it globally."""

    if not DependencyManager.pydantic_ai.has():
        LOGGER.debug("Skipping AI instrumentation (pydantic_ai not installed)")
        return

    try:
        from pydantic_ai import Agent
        from pydantic_ai.models.instrumented import InstrumentationSettings

        Agent.instrument_all(
            InstrumentationSettings(tracer_provider=provider, version=5)
        )
        LOGGER.debug("Enabled AI instrumentation")
    except Exception as e:
        LOGGER.debug("AI instrumentation failed: %s", e)


def _initialize_tracing() -> bool:
    """Initialize tracing, falling back to no-op tracers on failure."""
    if is_pyodide() or GLOBAL_SETTINGS.TRACING is False:
        return False

    try:
        _set_tracer_provider()
    except ModuleNotFoundError:
        LOGGER.warning(
            "Marimo cannot import the OpenTelemetry dependencies. Tracing "
            "is disabled for this process. Install marimo[otel] to enable "
            "tracing."
        )
        return False
    except Exception as e:
        LOGGER.warning(
            "Marimo failed to initialize tracing. Tracing is disabled for "
            "this process. Install a compatible version of marimo[otel] "
            "to enable tracing."
        )
        LOGGER.debug("Failed to initialize tracing", exc_info=e)
        return False

    return True


def create_tracer(trace_name: str) -> trace.Tracer:
    """Create a real or no-op tracer from the initialized backend."""

    if not _TRACING_AVAILABLE:
        return cast(Any, MockTracer())  # type: ignore[no-any-return]

    try:
        from opentelemetry import trace

        return trace.get_tracer(
            trace_name,
            attributes={
                "service.name": trace_name,
            },
        )

    except Exception as e:
        LOGGER.debug("Failed to create tracer: %s", e)

    return cast(Any, MockTracer())  # type: ignore[no-any-return]


def is_tracing_enabled() -> bool:
    """Return whether tracing initialized successfully."""
    return _TRACING_AVAILABLE


def capture_trace_context() -> dict[str, str] | None:
    """Serialize the current span and baggage before crossing a queue."""
    if not is_tracing_enabled():
        return None

    try:
        from opentelemetry.propagate import inject

        carrier: dict[str, str] = {}
        inject(carrier)
        # A faulty custom propagator must not make the command undecodable.
        if not all(
            isinstance(k, str) and isinstance(v, str)
            for k, v in carrier.items()
        ):
            LOGGER.debug("Discarding invalid trace carrier")
            return None
        return carrier or None
    except Exception as e:
        LOGGER.debug("Failed to inject trace context", exc_info=e)
        return None


def _extract_context(headers: Mapping[str, str], base: Context) -> Context:
    from opentelemetry.propagate import extract

    try:
        return extract(carrier=dict(headers), context=base)
    except Exception as e:
        LOGGER.debug("Failed to extract trace context", exc_info=e)
        return base


@contextmanager
def attach_trace_context(
    headers: Mapping[str, str] | None,
    *,
    fallback_headers: Mapping[str, str] | None = None,
    inherit_current: bool = False,
) -> Iterator[None]:
    """Attach context from a queued command or incoming request headers.

    A request can inherit the ASGI host's baggage. Queued commands start
    from a fresh context so unrelated worker baggage cannot cross requests.
    """
    if not headers:
        headers, fallback_headers = fallback_headers, None
    if not headers or not is_tracing_enabled():
        yield
        return

    try:
        from opentelemetry import context as otel_context, trace

        base = (
            otel_context.get_current()
            if inherit_current
            else otel_context.Context()
        )
        ctx = _extract_context(headers, base)
        # WebSocket middleware may supply baggage without starting a span.
        if (
            fallback_headers
            and not trace.get_current_span(ctx).get_span_context().is_valid
        ):
            fallback = _extract_context(
                fallback_headers, otel_context.Context()
            )
            ctx = trace.set_span_in_context(
                trace.get_current_span(fallback), ctx
            )
        token = otel_context.attach(ctx)
    except Exception as e:
        LOGGER.debug("Failed to attach trace context", exc_info=e)
        yield
        return

    try:
        yield
    finally:
        otel_context.detach(token)


_TRACING_AVAILABLE = _initialize_tracing()

server_tracer = create_tracer("marimo.server")
kernel_tracer = create_tracer(_KERNEL_TRACER_NAME)
