# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import typing
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import starlette
from starlette import status
from starlette.datastructures import Secret
from starlette.exceptions import HTTPException
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import JSONResponse

from marimo import _loggers
from marimo._utils.http import FILE_VIEWER_COOKIE_PREFIX

if TYPE_CHECKING:
    from starlette.authentication import AuthenticationError
    from starlette.requests import HTTPConnection
    from starlette.responses import Response
    from starlette.types import ASGIApp, Receive, Scope, Send

from marimo._server.api.deps import AppState
from marimo._server.host.auth import (
    bearer_matches,
    host_header_ok,
    is_loopback,
)

LOGGER = _loggers.marimo_logger()
TOKEN_QUERY_PARAM = "access_token"


def _cookie_origin_allowed(conn: HTTPConnection) -> bool:
    if not conn.scope.get("marimo_partitioned_session"):
        return True
    if conn.scope["type"] == "http" and conn.scope["method"] in (
        "GET",
        "HEAD",
        "OPTIONS",
    ):
        return True

    hosts = conn.headers.getlist("host")
    if len(hosts) != 1:
        return False
    origins = conn.headers.getlist("origin")
    if not origins:
        # Non-browser clients can omit Origin. Fetch metadata must not
        # contradict that; a sibling origin is not trusted either.
        return conn.headers.get("sec-fetch-site") not in (
            "cross-site",
            "same-site",
        )
    if len(origins) != 1:
        return False
    origin, host = origins[0], hosts[0]
    # URL parsers normalize whitespace and empty delimiters, which are invalid
    # in an Origin header. Reject them before comparing authorities.
    if any(
        not value.isprintable()
        or any(char.isspace() for char in value)
        or any(char in value for char in "\\?#")
        or value.endswith(":")
        for value in (origin, host)
    ):
        return False
    try:
        source = urlsplit(origin)
        # CHIPS requires HTTPS. Compare against the public Host, not the
        # ASGI scheme: a TLS-terminating tunnel may speak HTTP to marimo.
        target = urlsplit("https://" + host)
        for parsed in (source, target):
            if parsed.hostname is None:
                return False
            authority = parsed.hostname
            if ":" in authority:
                authority = f"[{authority}]"
            if parsed.port is not None:
                authority += ":" + parsed.netloc.rsplit(":", 1)[1]
            if authority != parsed.netloc.lower():
                return False
        return (
            source.scheme == "https"
            and source.hostname is not None
            and source.hostname == target.hostname
            and (443 if source.port is None else source.port)
            == (443 if target.port is None else target.port)
            and source.username is None
            and source.password is None
            and not (source.path or source.query or source.fragment)
            and target.username is None
            and target.password is None
            and not (target.path or target.query or target.fragment)
        )
    except ValueError:
        return False


# Validates auth
# - Checking for existing session cookie (already authenticated)
# - Or authenticates by access_token in query params
# - Or authenticates by basic auth
def validate_auth(
    conn: HTTPConnection, form_dict: dict[str, str] | None = None
) -> bool:
    state = AppState.from_app(conn.app)
    auth_token = str(state.session_manager.auth_token)

    context = state.host_context
    client = conn.scope.get("client")
    if (
        conn.scope.get("method") == "POST"
        and conn.scope["path"] == state.base_url + "/api/kernel/execute"
        and context is not None
        and context.bridge.app_sessions is None
        and context.token
        and client is not None
        and is_loopback(client[0])
        and host_header_ok(conn.headers.get("host"), context.port)
        and bearer_matches(conn.headers.get("Authorization"), context.token)
    ):
        # Local agent credentials must not become browser login cookies.
        return True

    # Check for session cookie
    session_secret = getattr(conn.app.state, "session_secret", SESSION_SECRET)
    cookie_session = CookieSession(conn.session, secret=session_secret)

    # Validate the cookie. The cookie stores a keyed hash of the token,
    # never the token itself.
    if _matches(
        cookie_session.get_access_token(),
        hash_access_token(auth_token, secret=session_secret),
    ) and _cookie_origin_allowed(conn):
        return True  # Success

    # Check for access_token
    if TOKEN_QUERY_PARAM in conn.query_params:
        # Validate the access_token
        if _matches(conn.query_params[TOKEN_QUERY_PARAM], auth_token):
            LOGGER.debug("Validated access_token from query param")
            # Set the cookie
            cookie_session.set_access_token(auth_token)
            return True  # Success

    # Check for form data
    if form_dict is not None:
        # Validate the access_token
        password = form_dict.get("password")
        if password and _matches(password, auth_token):
            LOGGER.debug("Validated access_token from form data")
            # Set the cookie
            cookie_session.set_access_token(auth_token)
            return True
        else:
            LOGGER.warning("Invalid password from form data.")
            return False

    # Check for Authorization header (Bearer or Basic)
    auth = conn.headers.get("Authorization")
    if auth is not None:
        scheme, _, credentials = auth.partition(" ")
        scheme_lower = scheme.lower()

        if scheme_lower == "bearer" and _matches(credentials, auth_token):
            LOGGER.debug("Validated bearer token from header")
            cookie_session.set_access_token(auth_token)
            return True  # Success

        if scheme_lower == "basic":
            username, password = _parse_basic_auth_credentials(credentials)
            if username and password and _matches(password, auth_token):
                LOGGER.debug("Validated basic auth from header")
                cookie_session.set_access_token(auth_token)
                cookie_session.set_username(username)
                return True  # Success

    LOGGER.debug("Invalid auth")
    return False


def _matches(given: str, expected: str) -> bool:
    # compare_digest rejects str with non-ASCII characters.
    return hmac.compare_digest(given.encode(), expected.encode())


def _parse_basic_auth_credentials(
    credentials: str,
) -> tuple[str | None, str | None]:
    try:
        decoded = base64.b64decode(credentials).decode("utf-8")
    except Exception:
        LOGGER.debug("Invalid base64 in basic auth credentials")
        return None, None

    username, _, password = decoded.partition(":")

    if not password:
        return None, None

    LOGGER.debug("Parsed basic auth credentials for user: %s", username)

    return username, password


def raise_basic_auth_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authorization header required",
        headers={"WWW-Authenticate": "Basic"},
    )


def on_auth_error(
    request: HTTPConnection, error: AuthenticationError
) -> JSONResponse:
    del request
    del error
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"detail": "Authorization header required"},
        headers={"WWW-Authenticate": "Basic"},
    )


# Used when no stable server.session_secret is configured.
SESSION_SECRET = Secret(secrets.token_hex(32))


def hash_access_token(
    token: str, *, secret: str | Secret = SESSION_SECRET
) -> str:
    """Keyed hash of the auth token, safe to store in the session cookie.

    The session cookie is signed by starlette (tamper-proof) but not
    encrypted, so its contents are readable by anyone holding the cookie.
    Storing `HMAC(secret, token)` rather than the token means a leaked
    cookie does not leak the token itself and cannot be replayed as a
    bearer token or `?access_token=` query param.
    """
    return hmac.new(
        str(secret).encode(), token.encode(), hashlib.sha256
    ).hexdigest()


class CookieSession:
    """
    Wrapper around starlette's Session to add typesafety
    """

    def __init__(
        self,
        session_state: dict[str, Any],
        *,
        secret: str | Secret = SESSION_SECRET,
    ) -> None:
        self.session_state = session_state
        self.secret = secret

    def get_access_token(self) -> str:
        """Returns the hashed access token stored in the session, or ""."""
        access_token: str = self.session_state.get("access_token", "")
        return access_token

    def get_username(self) -> str:
        username: str = self.session_state.get("username", "")
        return username

    def set_access_token(self, token: str) -> None:
        """Stores a keyed hash of `token`; the raw token never hits the cookie."""
        self.session_state["access_token"] = hash_access_token(
            token, secret=self.secret
        )

    def set_username(self, username: str) -> None:
        self.session_state["username"] = username


class FileViewerCookie:
    """Browser credential for native file requests, including images and media."""

    def __init__(self, *, secure: bool, partitioned: bool) -> None:
        from itsdangerous import Signer

        # Scope the credential to this running app. Sessions end on restart.
        self.signer = Signer(secrets.token_bytes(32))
        self.secure = secure or partitioned
        self.partitioned = partitioned

    @staticmethod
    def _name(connection: HTTPConnection) -> str:
        state = AppState.from_app(connection.app)
        namespace = f"{state.maybe_port}:{state.base_url}".encode()
        return (
            FILE_VIEWER_COOKIE_PREFIX
            + hashlib.sha256(namespace).hexdigest()[:16]
        )

    def viewer(self, connection: HTTPConnection) -> str | None:
        from itsdangerous import BadSignature

        cookie = connection.cookies.get(self._name(connection))
        if cookie is None:
            return None
        try:
            return self.signer.unsign(cookie).decode("ascii")
        except (BadSignature, UnicodeError):
            return None

    def initialize(self, request: HTTPConnection, response: Response) -> None:
        if self.viewer(request) is not None:
            return
        value = self.signer.sign(secrets.token_urlsafe(32)).decode("ascii")
        response.set_cookie(
            self._name(request),
            value,
            # The browser knows the external mount path, including proxy prefixes.
            path=None,
            httponly=True,
            secure=self.secure or request.url.scheme == "https",
            samesite="none" if self.partitioned else "lax",
        )
        if self.partitioned:
            # Python versions before 3.14 lack the partitioned cookie flag.
            key, header = response.raw_headers[-1]
            response.raw_headers[-1] = (key, header + b"; Partitioned")


class CustomSessionMiddleware(SessionMiddleware):
    """
    Wrapper around starlette's SessionMiddleware to:
     - customize the session cookie based on the port and base URL
     - honor the configured partitioned-cookie attributes
    """

    def __init__(
        self,
        app: ASGIApp,
        secret_key: str | Secret,
        session_cookie: str = "session",
        max_age: int | None = 14 * 24 * 60 * 60,  # 14 days, in seconds
        path: str = "/",
        same_site: typing.Literal["lax", "strict", "none"] = "lax",
        https_only: bool = False,
        domain: str | None = None,
        *,
        partitioned: bool = False,
    ) -> None:
        from packaging import version

        self.partitioned = partitioned
        if partitioned:
            same_site = "none"
            https_only = True

        # We can't update the cookie here since
        # we don't have access to the app state

        self.original_session_cookie = session_cookie
        self.original_path = path

        if version.parse(starlette.__version__) >= version.parse("0.32.0"):
            # Domain was added in 0.32.0; we currently don't use it.
            super().__init__(
                app,
                secret_key,
                session_cookie,
                max_age,
                path,
                same_site,
                https_only,
                domain,
            )
        else:
            super().__init__(
                app,
                secret_key,
                session_cookie,
                max_age,
                path,
                same_site,
                https_only,
            )

        if partitioned:
            # Use the same attributes for creation, refresh, and deletion,
            # including on Python versions whose cookies lack CHIPS support.
            self.security_flags += "; partitioned"

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        state = AppState.from_app(scope["app"])
        scope["marimo_partitioned_session"] = self.partitioned

        # We key the token cookie by port to avoid conflicts
        # with multiple marimo instances running on the same host
        cookie_name = self.original_session_cookie
        maybe_port = state.maybe_port
        if maybe_port is not None:
            cookie_name = f"{cookie_name}_{maybe_port}"

        base_url = getattr(state.state, "base_url", "")
        if base_url:
            slug = base_url.lstrip("/").replace("/", "_")
            if slug:
                cookie_name = f"{cookie_name}_{slug}"
            self.path = base_url
        else:
            self.path = self.original_path

        self.session_cookie = cookie_name

        return await super().__call__(scope, receive, send)


# Wrapper around starlette's AuthenticationMiddleware to
# restore the 'user' key in the request object if one was
# set by prior middleware
class CustomAuthenticationMiddleware(AuthenticationMiddleware):
    KEY = "_marimo_prev_user"

    def __init__(self, app: ASGIApp, *args: Any, **kwargs: Any) -> None:
        # The AuthenticationMiddleware sets the 'user' key in the scope, but
        # we want to keep the developer-defined user in the scope so that
        async def wrapped_app(
            scope: Scope, receive: Receive, send: Send
        ) -> None:
            # Get the developer-defined that we saved earlier
            developer_defined_user = scope.get(self.KEY)
            # Store it back in the scope
            if developer_defined_user is not None:
                scope["user"] = developer_defined_user
            await app(scope, receive, send)

        super().__init__(wrapped_app, *args, **kwargs)

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        # If a developer has defined a user, store it in scope
        # so that the wrapped app can access it
        developer_defined_user = scope.get("user")
        scope[self.KEY] = developer_defined_user
        await super().__call__(scope, receive, send)
        # Delete the key from scope
        del scope[self.KEY]
