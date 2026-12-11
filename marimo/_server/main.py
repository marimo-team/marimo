# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware

from marimo import _loggers
from marimo._config.config import DEFAULT_CONFIG
from marimo._config.config_schema import ServerConfig
from marimo._server.api.auth import (
    SESSION_SECRET,
    CustomAuthenticationMiddleware,
    CustomSessionMiddleware,
    FileViewerCookie,
    on_auth_error,
)
from marimo._server.api.middleware import (
    AuthBackend,
    OpenTelemetryMiddleware,
    ProxyMiddleware,
    SkewProtectionMiddleware,
    TimeoutMiddleware,
    WebSocketOriginMiddleware,
)
from marimo._server.api.router import build_routes
from marimo._server.errors import handle_error
from marimo._server.host.middleware import HostApiMiddleware
from marimo._server.lsp import LspServer
from marimo._server.registry import MIDDLEWARE_REGISTRY
from marimo._utils.http import (
    HTTPException as MarimoHTTPException,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from starlette.types import Lifespan

LOGGER = _loggers.marimo_logger()


@dataclass
class LspPorts:
    pylsp: int | None
    copilot: int | None


# Create app
def create_starlette_app(
    *,
    base_url: str,
    host: str | None = None,
    middleware: list[Middleware] | None = None,
    lifespan: Lifespan[Starlette] | None = None,
    enable_auth: bool = True,
    allow_origins: tuple[str, ...] | None = None,
    lsp_servers: list[LspServer] | None = None,
    skew_protection: bool = True,
    timeout: float | None = None,
    server_config: ServerConfig | None = None,
) -> Starlette:
    server_config = (
        server_config if server_config is not None else DEFAULT_CONFIG.server
    )
    session_secret = server_config.session_secret or SESSION_SECRET
    final_middlewares: list[Middleware] = [
        Middleware(
            WebSocketOriginMiddleware,
            allow_origins=allow_origins or (),
            host=host,
        ),
        # Handle host API requests before the editor's middleware.
        Middleware(HostApiMiddleware, base_url=base_url),
    ]

    if allow_origins is None:
        allow_origins = ("localhost", "127.0.0.1") + (
            (host,) if host is not None else ()
        )

    if enable_auth:
        final_middlewares.extend(
            [
                Middleware(
                    CustomSessionMiddleware,
                    secret_key=session_secret,
                    https_only=server_config.session_cookie_secure,
                    partitioned=server_config.session_cookie_partitioned,
                ),
            ]
        )

    # Do not reflect credentials for wildcard origins.
    allow_credentials = "*" not in allow_origins

    final_middlewares.extend(
        [
            Middleware(OpenTelemetryMiddleware),
            Middleware(
                CustomAuthenticationMiddleware,
                backend=AuthBackend(should_authenticate=enable_auth),
                on_error=on_auth_error,
            ),
            Middleware(
                CORSMiddleware,
                allow_origins=allow_origins,
                allow_credentials=allow_credentials,
                allow_methods=["*"],
                allow_headers=["*"],
                expose_headers=["Content-Disposition"],
            ),
        ]
    )

    if skew_protection:
        final_middlewares.append(Middleware(SkewProtectionMiddleware))

    if lsp_servers is not None:
        final_middlewares.extend(
            _create_lsps_proxy_middleware(
                base_url=base_url, servers=lsp_servers
            )
        )

    if middleware:
        final_middlewares.extend(middleware)

    final_middlewares.extend(MIDDLEWARE_REGISTRY.get_all())

    app = Starlette(
        routes=build_routes(base_url=base_url),
        middleware=final_middlewares,
        lifespan=lifespan,
        exception_handlers={
            Exception: handle_error,
            HTTPException: handle_error,
            MarimoHTTPException: handle_error,
            ModuleNotFoundError: handle_error,
        },
    )
    if timeout is not None:
        app.add_middleware(
            TimeoutMiddleware,
            app_state=app.state,
            timeout_duration_minutes=timeout,
        )
    app.state.file_viewer_cookie = FileViewerCookie(
        secure=server_config.session_cookie_secure,
        partitioned=server_config.session_cookie_partitioned,
    )
    app.state.session_secret = session_secret
    return app


def _create_lsps_proxy_middleware(
    base_url: str, *, servers: list[LspServer]
) -> Iterator[Middleware]:
    return (
        Middleware(
            ProxyMiddleware,
            proxy_path=f"{base_url}/lsp/{server.id}",
            target_url=f"http://127.0.0.1:{server.port}",
            websocket_headers={"Marimo-LSP-Token": server.auth_token},
        )
        for server in servers
    )
