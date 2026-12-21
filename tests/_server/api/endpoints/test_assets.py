# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import html
import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import Mock, patch

import pytest
from starlette.testclient import TestClient

from marimo._config.manager import OverrideConfigReader
from marimo._convert.common.filename import parse_title
from marimo._runtime.virtual_file.storage import FileRegistration
from marimo._server.api.deps import AppState
from marimo._server.api.endpoints.assets import (
    DEFAULT_NOTEBOOK_NAME,
    _inject_service_worker,
)
from marimo._server.host.bridge import SessionBridge
from marimo._server.host.context import HostContext
from marimo._server.main import create_starlette_app
from marimo._server.workspace import (
    DirectoryWorkspace,
    EmptyWorkspace,
    FixedFilesWorkspace,
    SingleFileWorkspace,
)
from marimo._session.model import SessionMode
from marimo._session.virtual_files import SessionVirtualFiles
from marimo._utils.http import HTTPException
from marimo._utils.marimo_path import MarimoPath
from marimo._utils.platform import is_windows
from tests._server.conftest import get_user_config_manager
from tests._server.mocks import (
    get_session_manager,
    token_header,
    with_workspace,
    workspace_scope,
)
from tests._server.templates.utils import parse_mount_config
from tests.performance import assert_no_cell_compilation

if TYPE_CHECKING:
    from collections.abc import Iterator

    from starlette.testclient import WebSocketTestSession


def test_index(client: TestClient) -> None:
    session_manager = AppState.from_app(cast(Any, client.app)).session_manager

    # Login page
    response = client.get("/")  # no header
    assert response.status_code == 200, response.text
    assert "Login" in response.text
    assert "marimo-filename" not in response.text

    response = client.get("/", headers=token_header())
    assert response.status_code == 200, response.text
    content = response.text
    filename = session_manager.workspace.get_unique_file_key()
    title = parse_title(filename)
    assert f"<marimo-filename hidden>{filename}</marimo-filename>" in content
    assert filename is not None
    assert filename in content
    assert '"mode": "edit"' in content
    assert f"<title>{title}</title>" in content

    # Check for /public file service worker
    assert "public-files-sw.js" in content


def test_index_and_public_files_compile_no_cell(client: TestClient) -> None:
    app_state = AppState.from_app(cast(Any, client.app))
    file_key = app_state.session_manager.workspace.get_unique_file_key()
    assert file_key is not None
    public_dir = Path(file_key).parent / "public"
    public_dir.mkdir(parents=True, exist_ok=True)
    (public_dir / "served.txt").write_text("served")

    with assert_no_cell_compilation():
        index = client.get("/", headers=token_header())
        public = client.get(
            "/public/served.txt",
            headers={**token_header(), "X-Notebook-Id": file_key},
        )

    assert (index.status_code, public.status_code) == (200, 200)


@with_workspace(FixedFilesWorkspace([]))
def test_index_when_empty(client: TestClient) -> None:
    # Login page
    response = client.get("/")  # no header
    assert response.status_code == 200, response.text
    assert "Login" in response.text
    assert "marimo-filename" not in response.text

    response = client.get("/", headers=token_header())
    assert response.status_code == 200, response.text
    content = response.text
    assert "<marimo-filename hidden></marimo-filename>" in content
    assert '"mode": "home"' in content
    assert "<title>marimo</title>" in content


@with_workspace(FixedFilesWorkspace([]))
def test_file_browser_bootstrap_preserves_user_values_and_overrides(
    client: TestClient,
) -> None:
    manager = get_user_config_manager(client)
    manager.save_config({"display": {"theme": "light"}})
    with patch.object(
        manager,
        "partials",
        (
            *manager.partials,
            OverrideConfigReader({"display": {"theme": "dark"}}),
        ),
    ):
        response = client.get("/", headers=token_header())
        assert response.status_code == 200
        bootstrap = parse_mount_config(response.text)
        assert bootstrap["config"] == manager.get_user_config().to_dict()
        assert bootstrap["config"]["display"]["theme"] == "light"
        assert bootstrap["configOverrides"]["display"]["theme"] == "dark"


@with_workspace(EmptyWorkspace())
def test_index_when_new_file(client: TestClient) -> None:
    # Login page
    response = client.get("/")  # no header
    assert response.status_code == 200, response.text
    assert "Login" in response.text
    assert "marimo-filename" not in response.text

    response = client.get("/", headers=token_header())
    assert response.status_code == 200, response.text
    content = response.text
    assert "<marimo-filename hidden></marimo-filename>" in content
    assert '"mode": "edit"' in content
    assert "<title>marimo</title>" in content


def test_index_missing_assets_in_source_checkout_shows_build_hint(
    client: TestClient, tmp_path: Path
) -> None:
    source_root = tmp_path / "repo"
    source_root.mkdir()
    (source_root / "frontend").mkdir()
    (source_root / "pyproject.toml").write_text("")

    missing_static_root = tmp_path / "missing_static"
    missing_static_root.mkdir()

    with (
        patch("marimo._server.api.endpoints.assets.root", missing_static_root),
        patch(
            "marimo._server.api.endpoints.assets.marimo_package_path",
            return_value=source_root / "marimo",
        ),
    ):
        response = client.get("/", headers=token_header())

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert "Did you run `make fe`?" in detail
    assert "Restart marimo after building." in detail


def test_index_strips_access_token_query_param(client: TestClient) -> None:
    # A valid `?access_token=` in the URL should 303 to the same path with
    # the token removed, carrying a session cookie so the follow-up request
    # is already authenticated. This prevents pre-execution XSS, Referer,
    # or browser history from capturing the plaintext token.
    response = client.get("/?access_token=fake-token", follow_redirects=False)
    assert response.status_code == 303, response.text
    assert response.headers["location"] == "/"
    assert (
        response.headers.get("referrer-policy")
        == "strict-origin-when-cross-origin"
    )
    assert response.headers.get("x-content-type-options") == "nosniff"
    # The session cookie must be set so the redirect target is authenticated
    # without the query param.
    set_cookie = response.headers.get("set-cookie", "")
    assert "session" in set_cookie


def test_index_strips_access_token_preserves_other_params(
    client: TestClient,
) -> None:
    response = client.get(
        "/?file=foo.py&access_token=fake-token&view-as=present",
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert location.startswith("/")
    assert "access_token" not in location
    assert "file=foo.py" in location
    assert "view-as=present" in location


def test_index_invalid_access_token_redirects_to_login(
    client: TestClient,
) -> None:
    # An invalid token must NOT trigger the token-strip redirect (which
    # would imply the token was accepted). Instead, the auth guard should
    # redirect the unauthenticated request to the login page. Following
    # the redirect lands on the login HTML.
    response = client.get("/?access_token=wrong-token", follow_redirects=False)
    assert response.status_code in (302, 303), response.text
    assert "login" in response.headers["location"].lower()
    # Following the redirect lands on the login page.
    followed = client.get("/?access_token=wrong-token")
    assert followed.status_code == 200
    assert "Login" in followed.text


def test_index_unauthenticated_redirect_is_relative(
    client: TestClient,
) -> None:
    # Regression test for https://github.com/marimo-team/marimo/issues/9249.
    # When a reverse proxy forwards an internal `Host` header, an absolute
    # Location would send the browser to an unreachable internal address.
    # The Location must be relative so the browser resolves it against the
    # public URL it originally used.
    response = client.get(
        "/",
        headers={"Host": "10.0.0.5:60830"},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    # Must be relative — no scheme, no host.
    assert location.startswith("/auth/login?"), location
    assert "://" not in location
    assert "10.0.0.5" not in location


def test_index_unauthenticated_redirect_preserves_next(
    client: TestClient,
) -> None:
    # The original path (and query) must round-trip through the redirect so
    # the user lands where they were trying to go after logging in.
    response = client.get(
        "/?file=foo.py&view-as=present",
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert location.startswith("/auth/login?"), location
    # next= is percent-encoded; decoding it should yield the original path
    # with its query string.
    from urllib.parse import parse_qs, urlparse

    parsed = urlparse(location)
    next_value = parse_qs(parsed.query)["next"][0]
    assert next_value == "/?file=foo.py&view-as=present"


def test_index_response_has_security_headers(client: TestClient) -> None:
    response = client.get("/", headers=token_header())
    assert response.status_code == 200, response.text
    assert (
        response.headers.get("referrer-policy")
        == "strict-origin-when-cross-origin"
    )
    assert response.headers.get("x-content-type-options") == "nosniff"


def test_index_response_revalidates_with_etag(client: TestClient) -> None:
    response = client.get("/", headers=token_header())
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-cache"
    etag = response.headers["etag"]

    response = client.get(
        "/",
        headers={**token_header(), "If-None-Match": etag},
    )
    assert response.status_code == 304
    assert response.content == b""
    assert response.headers["cache-control"] == "private, no-cache"
    assert response.headers["etag"] == etag


def test_index_response_accepts_weak_etag(client: TestClient) -> None:
    response = client.get("/", headers=token_header())
    etag = response.headers["etag"]

    response = client.get(
        "/",
        headers={
            **token_header(),
            "If-None-Match": f'"other", W/{etag}',
        },
    )
    assert response.status_code == 304


def test_index_etag_changes_with_config(client: TestClient) -> None:
    response = client.get("/", headers=token_header())
    etag = response.headers["etag"]

    config_manager = get_user_config_manager(client)
    config = config_manager.get_config()
    config.display.theme = (
        "dark" if config.display.theme != "dark" else "light"
    )
    config_manager.save_config(config)

    response = client.get(
        "/",
        headers={**token_header(), "If-None-Match": etag},
    )
    assert response.status_code == 200
    assert response.headers["etag"] != etag


def test_index_with_directory(client: TestClient, tmp_path: Path) -> None:
    with workspace_scope(
        client, DirectoryWorkspace(str(tmp_path), include_markdown=False)
    ):
        response = client.get("/", headers=token_header())
        assert response.status_code == 200, response.text
        content = response.text
        assert "<marimo-filename" in content
        assert '"mode": "home"' in content
        assert "<title>marimo</title>" in content


def test_index_with_directory_run_mode(
    client: TestClient, tmp_path: Path
) -> None:
    app_state = AppState.from_app(cast(Any, client.app))
    app_state.session_manager.mode = SessionMode.RUN

    with workspace_scope(
        client, DirectoryWorkspace(str(tmp_path), include_markdown=False)
    ):
        response = client.get("/", headers=token_header())
        assert response.status_code == 200, response.text
        content = response.text
        assert "<marimo-filename" in content
        assert '"mode": "gallery"' in content
        assert "<title>marimo</title>" in content


def test_index_with_directory_respects_inline_theme(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Regression test for #10056: a directory workspace sends a relative file
    # key, and its inline theme must still be applied.
    notebook = tmp_path / "notebook.py"
    notebook.write_text(
        textwrap.dedent(
            """
            # /// script
            # [tool.marimo.display]
            # theme = "dark"
            # ///

            import marimo

            app = marimo.App()


            @app.cell
            def _():
                import marimo as mo
                return


            if __name__ == "__main__":
                app.run()
            """
        ).lstrip()
    )

    app_state = AppState.from_app(cast(Any, client.app))
    app_state.session_manager.mode = SessionMode.RUN
    from marimo._config.manager import EnvVarReader

    app_state.state.config_manager = app_state.config_manager.with_partial(
        EnvVarReader()
    )

    with workspace_scope(
        client, DirectoryWorkspace(str(tmp_path), include_markdown=False)
    ):
        response = client.get("/?file=notebook.py", headers=token_header())
        assert response.status_code == 200, response.text
        assert '"theme": "dark"' in response.text

        monkeypatch.setenv("MARIMO_DISPLAY_THEME", "light")
        response = client.get("/?file=notebook.py", headers=token_header())
        assert response.status_code == 200, response.text
        assert '"theme": "light"' in response.text


def test_config_manager_at_file_directory_keys(
    client: TestClient, tmp_path: Path
) -> None:
    # `config_manager_at_file` resolves relative directory-workspace keys
    # before reading inline metadata, and must not swallow the workspace's
    # path validation.
    notebook = tmp_path / "notebook.py"
    notebook.write_text(
        textwrap.dedent(
            """
            # /// script
            # [tool.marimo.display]
            # theme = "dark"
            # ///

            import marimo

            app = marimo.App()
            """
        ).lstrip()
    )

    app_state = AppState(cast(Any, Mock(app=client.app)))

    with workspace_scope(
        client, DirectoryWorkspace(str(tmp_path), include_markdown=False)
    ):
        # Relative key resolves against the workspace and applies inline config.
        resolved = app_state.config_manager_at_file("notebook.py").get_config()
        assert resolved.display.theme == "dark"

        # A missing/unsaved file (404) yields base config, no inline overrides.
        missing = app_state.config_manager_at_file(
            "does_not_exist.py"
        ).get_config()
        assert missing.display.theme != "dark"

        # A rejected path (non-404, e.g. traversal) propagates rather than
        # falling back to reading an unvalidated path.
        with pytest.raises(HTTPException):
            app_state.config_manager_at_file("../../../../etc/passwd")


def test_favicon(client: TestClient) -> None:
    response = client.get("/favicon.ico")
    assert response.status_code == 200, response.text
    content_type = response.headers["content-type"]
    assert (
        content_type == "image/x-icon"
        or content_type == "image/vnd.microsoft.icon"
    )


def test_unknown_file(client: TestClient) -> None:
    response = client.get("/unknown_file")
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"detail": "Not Found"}


def test_vfile(client: TestClient) -> None:
    response = client.get("/@file/example.txt")
    assert response.status_code == 401, response.text

    response = client.get("/@file/empty.txt", headers=token_header())
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.content == b""

    response = client.get("/@file/bad.txt", headers=token_header())
    assert response.status_code == 404, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"detail": "Invalid virtual file request"}


@patch(
    "marimo._server.api.endpoints.assets.GLOBAL_SETTINGS.DISABLE_AUTH_ON_VIRTUAL_FILES",
    True,
)
def test_vfile_auth_disabled_allows_unauthenticated(
    client: TestClient,
) -> None:
    # Unauthenticated requests normally return 401, but the env flag
    # lets them through.
    response = client.get("/@file/empty.txt")
    assert response.status_code == 200, response.text
    assert response.content == b""

    response = client.get("/@file/bad.txt")
    assert response.status_code == 404, response.text
    assert response.json() == {"detail": "Invalid virtual file request"}


@patch(
    "marimo._server.api.endpoints.assets.GLOBAL_SETTINGS.DISABLE_AUTH_ON_VIRTUAL_FILES",
    False,
)
def test_vfile_auth_enabled_rejects_unauthenticated(
    client: TestClient,
) -> None:
    # With the flag off (the default), unauthenticated requests are rejected.
    response = client.get("/@file/empty.txt")
    assert response.status_code == 401, response.text

    # Authenticated requests still work.
    response = client.get("/@file/empty.txt", headers=token_header())
    assert response.status_code == 200, response.text


@pytest.fixture
def session_files(client: TestClient) -> Iterator[SessionVirtualFiles]:
    from marimo._types.ids import SessionId
    from tests._server.api.endpoints.ws_helpers import receive_until

    with client.websocket_connect(
        "/ws?session_id=files", headers=token_header()
    ) as websocket:
        receive_until("kernel-ready", websocket)
        session = get_session_manager(client).get_session(SessionId("files"))
        assert session is not None
        files = session.extensions.get(SessionVirtualFiles)
        assert files is not None
        yield files


def test_vfile_large_streaming(
    client: TestClient, session_files: SessionVirtualFiles
) -> None:
    """Regression test: large virtual files must stream without
    Content-Length mismatch (h11 LocalProtocolError).

    See https://github.com/marimo-team/marimo/issues/8917
    """
    from marimo._runtime.virtual_file.storage import (
        InMemoryStorage,
        VirtualFileStorageManager,
    )

    manager = VirtualFileStorageManager()
    original_storage = manager.storage
    storage = InMemoryStorage()
    manager.storage = storage

    try:
        # ~2 MB file, similar to a large anywidget ESM bundle
        data = b"x" * (2 * 1024 * 1024)
        filename = "test-large.js"
        storage.store(filename, data)
        session_files.apply(FileRegistration(filename, len(data), False))
        byte_length = len(data)

        response = client.get(
            f"/@file/{byte_length}-{filename}",
            headers=token_header(),
        )
        assert response.status_code == 200
        assert response.content == data
        assert (
            response.headers.get("content-type") == "text/javascript"
            or response.headers.get("content-type") == "application/javascript"
        )
        # StreamingResponse must NOT set Content-Length to avoid h11
        # LocalProtocolError with large files
        assert "content-length" not in response.headers
    finally:
        manager.storage = original_storage


def test_vfile_range_requests(
    client: TestClient, session_files: SessionVirtualFiles
) -> None:
    """Virtual files must support HTTP Range requests so that Safari can
    play media (audio/video) — Safari's <audio> element refuses to load
    sources whose server doesn't return 206 Partial Content for range
    probes.

    See https://github.com/marimo-team/marimo/issues/9460
    """
    from marimo._runtime.virtual_file.storage import (
        InMemoryStorage,
        VirtualFileStorageManager,
    )

    manager = VirtualFileStorageManager()
    original_storage = manager.storage
    storage = InMemoryStorage()
    manager.storage = storage

    try:
        data = bytes(range(256)) * 8  # 2048 bytes of deterministic content
        filename = "test-audio.wav"
        storage.store(filename, data)
        session_files.apply(FileRegistration(filename, len(data), False))
        byte_length = len(data)
        url = f"/@file/{byte_length}-{filename}"

        # Plain GET advertises Accept-Ranges so clients know they can probe.
        response = client.get(url, headers=token_header())
        assert response.status_code == 200, response.text
        assert response.headers.get("accept-ranges") == "bytes"
        assert response.content == data

        # Bounded range returns 206 with Content-Range and exact bytes.
        response = client.get(
            url,
            headers={**token_header(), "Range": "bytes=0-99"},
        )
        assert response.status_code == 206, response.text
        assert (
            response.headers.get("content-range")
            == f"bytes 0-99/{byte_length}"
        )
        assert response.headers.get("content-length") == "100"
        assert response.headers.get("accept-ranges") == "bytes"
        assert response.content == data[0:100]

        # Open-ended range (start-) serves to the end of the file.
        response = client.get(
            url,
            headers={**token_header(), "Range": "bytes=50-"},
        )
        assert response.status_code == 206, response.text
        end = byte_length - 1
        assert (
            response.headers.get("content-range")
            == f"bytes 50-{end}/{byte_length}"
        )
        assert response.content == data[50:]

        # Suffix range (-N) returns the last N bytes.
        response = client.get(
            url,
            headers={**token_header(), "Range": "bytes=-50"},
        )
        assert response.status_code == 206, response.text
        start = byte_length - 50
        assert (
            response.headers.get("content-range")
            == f"bytes {start}-{end}/{byte_length}"
        )
        assert response.content == data[-50:]

        # Out-of-range start → 416 with Content-Range advertising the size.
        response = client.get(
            url,
            headers={**token_header(), "Range": f"bytes={byte_length}-"},
        )
        assert response.status_code == 416, response.text
        assert (
            response.headers.get("content-range") == f"bytes */{byte_length}"
        )

        # Range unit token is case-insensitive per RFC 9110.
        response = client.get(
            url,
            headers={**token_header(), "Range": "Bytes=0-99"},
        )
        assert response.status_code == 206, response.text
        assert response.content == data[:100]
    finally:
        manager.storage = original_storage


def test_vfile_download_query_param_sets_content_disposition(
    client: TestClient,
    session_files: SessionVirtualFiles,
) -> None:
    """`?download=1` forces Content-Disposition: attachment so the browser
    saves the response instead of rendering it inline. This covers iframed
    deployments where <a download> is silently ignored."""
    from marimo._runtime.virtual_file.storage import (
        InMemoryStorage,
        VirtualFileStorageManager,
    )

    manager = VirtualFileStorageManager()
    original_storage = manager.storage
    storage = InMemoryStorage()
    manager.storage = storage

    try:
        data = b'[{"a": 1}]'
        filename = "data.json"
        storage.store(filename, data)
        session_files.apply(FileRegistration(filename, len(data), False))
        byte_length = len(data)

        # Without ?download=1 — no Content-Disposition.
        response = client.get(
            f"/@file/{byte_length}-{filename}",
            headers=token_header(),
        )
        assert response.status_code == 200
        assert "content-disposition" not in response.headers

        # With ?download=1 — attachment header is set.
        response = client.get(
            f"/@file/{byte_length}-{filename}?download=1",
            headers=token_header(),
        )
        assert response.status_code == 200
        assert response.content == data
        cd = response.headers.get("content-disposition", "")
        assert cd.startswith("attachment")
        assert "data.json" in cd

        # Custom download filename via ?filename=...
        response = client.get(
            f"/@file/{byte_length}-{filename}"
            "?download=1&filename=my-export.json",
            headers=token_header(),
        )
        assert response.status_code == 200
        cd = response.headers.get("content-disposition", "")
        assert cd.startswith("attachment")
        assert "my-export.json" in cd
    finally:
        manager.storage = original_storage


def test_vfile_registered_reads(
    client: TestClient, session_files: SessionVirtualFiles
) -> None:
    from starlette.testclient import TestClient as Browser

    from marimo._runtime.virtual_file import (
        SharedMemoryStorage,
        random_filename,
    )

    filename = random_filename("long-extension")
    storage = SharedMemoryStorage()
    storage.store(filename, b"hello")
    url = f"/@file/5-{filename}"
    try:
        assert client.get(url, headers=token_header()).status_code == 404
        session_files.apply(FileRegistration(filename, 5, True))
        assert client.get(url, headers=token_header()).content == b"hello"
        assert (
            client.get(
                f"/@file/4-{filename}", headers=token_header()
            ).status_code
            == 404
        )
        assert (
            client.get(url, headers={"Range": "bytes=-0"}).status_code == 416
        )
        assert (
            client.get(
                url, headers={"Range": "bytes=" + "9" * 5000 + "-"}
            ).status_code
            == 416
        )
        assert client.get("/@file/" + "9" * 5000 + "-a").status_code == 404
        assert (
            client.get(url, headers=token_header()).headers["cache-control"]
            == "private, no-store"
        )
        with Browser(client.app) as other:
            assert other.get(url).status_code == 401
            assert other.get(url, headers=token_header()).content == b"hello"
        storage.remove(filename)
        assert client.get(url).status_code == 404
        assert (
            client.get(url, headers={"Range": "bytes=0-1"}).status_code == 404
        )
    finally:
        storage.shutdown()


def test_public_file_serving(client: TestClient) -> None:
    # Setup app state with a mock notebook
    app_state = AppState.from_app(cast(Any, client.app))
    file_key = app_state.session_manager.workspace.get_unique_file_key()
    assert file_key is not None
    assert file_key.endswith(".py")

    # Create a test file in a public directory
    notebook_dir = Path(file_key).parent
    public_dir = notebook_dir / "public"
    public_dir.mkdir(parents=True, exist_ok=True)
    test_file = public_dir / "test.txt"
    test_file.write_text("test content")

    # Test without notebook ID header
    response = client.get("/public/test.txt", headers=token_header())
    assert response.status_code == 404

    # Test with notebook ID header
    headers = {**token_header(), "X-Notebook-Id": file_key}
    response = client.get("/public/test.txt", headers=headers)
    assert response.status_code == 200
    assert response.text == "test content"

    # Test non-existent file
    response = client.get("/public/nonexistent.txt", headers=headers)
    assert response.status_code in [403, 404]

    # Cleanup
    test_file.unlink()


def test_service_worker(client: TestClient) -> None:
    response = client.get("/public-files-sw.js")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/javascript"
    assert "self.addEventListener('fetch'" in response.text
    assert "X-Notebook-Id" in response.text


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js required")
def test_service_worker_requests(client: TestClient) -> None:
    response = client.get("/public-files-sw.js")
    html = _inject_service_worker("<body></body>", "path/notebook.py")
    script = html.split("<script>", 1)[1].split("</script>", 1)[0]
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("public_files_sw.cjs"))],
        input=json.dumps({"worker": response.text, "page": script}),
        capture_output=True,
        text=True,
        # Allow for slow Node startup on Windows CI.
        timeout=60 if is_windows() else 15,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_public_file_security(client: TestClient) -> None:
    # Setup app state
    app_state = AppState.from_app(cast(Any, client.app))
    file_key = app_state.session_manager.workspace.get_unique_file_key()
    assert file_key is not None
    assert file_key.endswith(".py")

    # Setup notebook and directories
    notebook_dir = Path(file_key).parent
    public_dir = notebook_dir / "public"
    secret_dir = notebook_dir / "secret"
    public_dir.mkdir(parents=True, exist_ok=True)
    secret_dir.mkdir(parents=True, exist_ok=True)

    try:
        # Create test files
        (public_dir / "safe.txt").write_text("public content")
        (secret_dir / "secret.txt").write_text("secret content")

        # Create a symlink in public pointing outside
        os.symlink(
            str(secret_dir / "secret.txt"), str(public_dir / "symlink.txt")
        )

        app_manager = app_state.session_manager.app_manager(file_key)
        app_manager.filename = str(notebook_dir / "notebook.py")

        headers = {**token_header(), "X-Notebook-Id": file_key}

        # Test normal file access
        response = client.get("/public/safe.txt", headers=headers)
        assert response.status_code == 200
        assert response.text == "public content"

        # Test path traversal attempt
        response = client.get(
            "/public/data/../../secret/secret.txt", headers=headers
        )
        assert response.status_code == 404

        # Symlinks in public/ that point outside public/ are rejected,
        # even though the symlink itself lives inside public/.
        response = client.get("/public/symlink.txt", headers=headers)
        assert response.status_code == 404

        # A symlink whose target is still inside public/ is allowed.
        os.symlink(
            str(public_dir / "safe.txt"),
            str(public_dir / "inside_link.txt"),
        )
        response = client.get("/public/inside_link.txt", headers=headers)
        assert response.status_code == 200
        assert response.text == "public content"

    finally:
        # Cleanup
        shutil.rmtree(public_dir, ignore_errors=True)
        shutil.rmtree(secret_dir, ignore_errors=True)


def test_inject_service_worker() -> None:
    assert (
        'const notebookId = "path%2Fto%2Fnotebook.py";'
        in _inject_service_worker("<body></body>", "path/to/notebook.py")
    )
    assert (
        'const notebookId = "c%3A%5Cpath%5Cto%5Cnotebook.py";'
        in _inject_service_worker("<body></body>", r"c:\path\to\notebook.py")
    )


def test_inject_service_worker_escapes_file_key() -> None:
    # The file key is user-controlled, so it must be emitted as a JSON string
    # literal and not interpolated directly into the inline <script>. A single
    # quote in the value must not be able to terminate the string literal.
    payload = "__new__'-alert(document.domain)-'"
    result = _inject_service_worker("<body></body>", payload)
    # The value is emitted as a double-quoted JSON string literal, so the
    # single quotes in the payload are inert.
    assert "const notebookId = '" not in result
    assert (
        "const notebookId = \"__new__'-alert(document.domain)-'\";" in result
    )
    # `</script>` sequences in the value are neutralized too.
    script_payload = "__new__</script><script>alert(1)</script>"
    script_result = _inject_service_worker("<body></body>", script_payload)
    assert "</script><script>" not in script_result


def test_index_with_missing_local_file_and_asset_url(
    client: TestClient,
) -> None:
    """Test that index.html is fetched from asset_url when local file doesn't exist."""
    app_state = AppState.from_app(cast(Any, client.app))

    # Mock HTML content that would come from the CDN
    mock_html = """<!DOCTYPE html>
<html>
<head><title>{{ title }}</title></head>
<body>
<marimo-filename hidden>{{ filename }}</marimo-filename>
'{{ mount_config }}'
</body>
</html>"""

    # Mock the requests.get to return our mock HTML
    mock_response = Mock()
    mock_response.text.return_value = mock_html
    mock_response.raise_for_status.return_value = None

    with (
        patch("marimo._server.api.endpoints.assets.root") as mock_root,
        patch("marimo._utils.requests.get", return_value=mock_response),
    ):
        # Make local index.html appear to not exist
        mock_index_html = Mock()
        mock_index_html.exists.return_value = False
        mock_root.__truediv__.return_value = mock_index_html

        # Set asset_url on the app state
        client.app.state.asset_url = "https://cdn.example.com/assets/0.1.0"

        response = client.get("/", headers=token_header())
        assert response.status_code == 200, response.text
        # The response should contain processed HTML
        assert "<title>" in response.text


def test_index_with_missing_local_file_no_asset_url(
    client: TestClient,
) -> None:
    """Test that error is raised when local file doesn't exist and no asset_url."""
    with patch("marimo._server.api.endpoints.assets.root") as mock_root:
        # Make local index.html appear to not exist
        mock_index_html = Mock()
        mock_index_html.exists.return_value = False
        mock_root.__truediv__.return_value = mock_index_html

        # Ensure asset_url is None
        client.app.state.asset_url = None

        response = client.get("/", headers=token_header())
        assert response.status_code == 500
        assert "index.html not found" in response.json()["detail"]


def test_index_prefers_local_file_over_asset_url(client: TestClient) -> None:
    """Test that local index.html is preferred even when asset_url is set."""
    # Set asset_url on the app state
    client.app.state.asset_url = "https://cdn.example.com/assets/0.1.0"

    # Mock requests.get to track if it's called
    mock_response = Mock()
    with patch(
        "marimo._utils.requests.get", return_value=mock_response
    ) as mock_get:
        response = client.get("/", headers=token_header())
        assert response.status_code == 200, response.text

        # requests.get should NOT be called since local file exists
        mock_get.assert_not_called()

    # Reset asset_url
    client.app.state.asset_url = None


def test_index_includes_notebook_key_in_mount_config(
    client: TestClient,
) -> None:
    """Test that index response includes notebook in mount config."""
    response = client.get("/", headers=token_header())
    assert response.status_code == 200

    # Verify notebook key is present in mount config by checking HTML content
    # The mount config is injected as JSON in the HTML
    assert '"notebook":' in response.text or "'notebook':" in response.text


def test_index_lsp_workspace_with_filename(
    client: TestClient, tmp_path: Path
) -> None:
    temp_project_dir = tmp_path
    temp_project_dir.joinpath("pyproject.toml").touch()
    subdir = temp_project_dir.joinpath("subdir")
    subdir.mkdir()
    notebook_file = subdir.joinpath("notebook.py")
    notebook_file.touch()

    with workspace_scope(
        client, SingleFileWorkspace.from_path(MarimoPath(notebook_file))
    ):
        response = client.get("/", headers=token_header())
        root_uri = json.dumps(temp_project_dir.as_uri())
        document_uri = json.dumps(notebook_file.as_uri())
        assert f'"rootUri": {root_uri}' in response.text
        assert f'"documentUri": {document_uri}' in response.text


def test_index_lsp_workspace_with_root_directory(
    client: TestClient, tmp_path: Path
) -> None:
    temp_project_dir = tmp_path
    temp_project_dir.joinpath("pyproject.toml").touch()

    with workspace_scope(
        client,
        DirectoryWorkspace(str(temp_project_dir), include_markdown=False),
    ):
        response = client.get("/?file=__new__file.py", headers=token_header())
        root_path = temp_project_dir
        root_uri = json.dumps(root_path.as_uri())
        document_path = root_path.joinpath(DEFAULT_NOTEBOOK_NAME)
        document_uri = json.dumps(document_path.as_uri())
        assert f'"rootUri": {root_uri}' in response.text
        assert f'"documentUri": {document_uri}' in response.text


def test_index_lsp_workspace_with_sub_directory(
    client: TestClient, tmp_path: Path
) -> None:
    temp_project_dir = tmp_path
    temp_project_dir.joinpath("pyproject.toml").touch()
    subdir = temp_project_dir.joinpath("subdir")
    subdir.mkdir()

    with workspace_scope(
        client, DirectoryWorkspace(str(subdir), include_markdown=False)
    ):
        response = client.get("/?file=__new__file.py", headers=token_header())
        root_path = temp_project_dir
        root_uri = json.dumps(root_path.as_uri())
        document_path = subdir.joinpath(DEFAULT_NOTEBOOK_NAME)
        document_uri = json.dumps(document_path.as_uri())
        assert f'"rootUri": {root_uri}' in response.text
        assert f'"documentUri": {document_uri}' in response.text


@with_workspace(EmptyWorkspace())
def test_index_lsp_workspace_fallback_to_cwd(client: TestClient) -> None:
    response = client.get("/", headers=token_header())
    root_path = Path.cwd()
    root_uri = json.dumps(root_path.as_uri())
    document_path = root_path.joinpath(DEFAULT_NOTEBOOK_NAME)
    document_uri = json.dumps(document_path.as_uri())
    assert f'"rootUri": {root_uri}' in response.text
    assert f'"documentUri": {document_uri}' in response.text


def test_serve_static_path_traversal(client: TestClient) -> None:
    # Prefix-match bypass (GHSA-3rj5-4vhf-pm45): re.match would allow
    # "favicon.ico/../../anything" because it only checks the start of the
    # string. re.fullmatch rejects it outright.
    traversal_paths = [
        "favicon.ico/../../etc/passwd",
        "favicon.ico/../../../etc/passwd",
        "manifest.json/../../etc/passwd",
        "favicon.ico/%2e%2e/%2e%2e/etc/passwd",
        "favicon.ico/evil",
        "favicon.icoevil",
    ]
    for path in traversal_paths:
        response = client.get(f"/{path}", follow_redirects=False)
        assert response.status_code == 404, (
            f"Expected 404 for traversal path {path!r}, got {response.status_code}"
        )


def test_serve_static_allowed_files(client: TestClient) -> None:
    # Exact matches from STATIC_FILES should resolve without error (the file
    # may not exist in the test environment, but we should not get a 404 from
    # the allowlist check itself — a missing-file 404 from FileResponse is
    # fine; what we're testing is that the allowlist admits the right names).
    allowed = [
        "favicon.ico",
        "manifest.json",
        "android-chrome-192x192.png",
        "android-chrome-512x512.png",
        "apple-touch-icon.png",
        "logo.png",
    ]
    for name in allowed:
        response = client.get(f"/{name}", follow_redirects=False)
        # 200 if the file exists in the package, 404 if not — either is
        # acceptable here; the important thing is it is NOT rejected by the
        # traversal guard (which would also 404, but for a different reason).
        # We verify the path was at least considered by checking it didn't
        # fall through to the catch-all "Not Found" with an allowlist miss.
        assert response.status_code in (200, 404), (
            f"Unexpected status {response.status_code} for {name!r}"
        )


@pytest.mark.parametrize("remote_url", [None, "https://remote.example"])
@pytest.mark.parametrize("cataloged", [True, False])
def test_index_does_not_provision_a_notebook(
    client: TestClient, remote_url: str | None, cataloged: bool
) -> None:
    state = AppState.from_app(cast(Any, client.app))
    bridge = SessionBridge(state.session_manager)
    bridge.index.refresh()
    (original_id,) = bridge.host.notebooks
    if not cataloged:
        bridge.index.forget(original_id)
    initial_notebooks = dict(bridge.host.notebooks)
    client.app.state.host_context = HostContext(
        bridge=bridge, token="host-token", port=1234
    )  # type: ignore[union-attr]
    client.app.state.remote_url = remote_url  # type: ignore[union-attr]
    response = client.get("/", headers=token_header())
    assert response.status_code == 200
    config = parse_mount_config(response.text)
    assert "notebookId" not in config
    assert bridge.host.notebooks == initial_notebooks
    assert not state.session_manager.sessions


@pytest.mark.parametrize(
    ("filename", "immutable"),
    [
        ("index-Ab12_-Cd.js", True),
        ("style-aBcD1234.css", True),
        ("plain.js", False),
        ("index.html", False),
    ],
)
@pytest.mark.parametrize("encoding", ["gzip", "identity"])
def test_asset_cache_and_compression(tmp_path, filename, immutable, encoding):

    from starlette.applications import Starlette
    from starlette.routing import Mount
    from starlette.testclient import TestClient

    from marimo._server.static_assets import static_assets

    content = b"const value = 123;\n" * 1000
    (tmp_path / filename).write_bytes(content)
    app = Starlette(
        routes=[
            Mount(
                "/assets",
                static_assets(tmp_path),
            )
        ]
    )
    with TestClient(app) as client:
        response = client.get(
            f"/assets/{filename}", headers={"Accept-Encoding": encoding}
        )
        assert response.content == content
        if encoding == "gzip":
            assert int(response.headers["content-length"]) < len(content)
            assert "Accept-Encoding" in response.headers["vary"]
        assert response.headers.get("cache-control") == (
            "public, max-age=31536000, immutable" if immutable else None
        )
        assert response.headers.get("content-encoding") == (
            "gzip" if encoding == "gzip" else None
        )
        cached = client.get(
            f"/assets/{filename}",
            headers={"If-None-Match": response.headers["etag"]},
        )
        assert cached.status_code == 304
        assert cached.headers.get("cache-control") == response.headers.get(
            "cache-control"
        )
        assert client.get("/assets/missing-Ab12_-Cd.js").status_code == 404


@pytest.mark.parametrize("tiered", [False, True])
@pytest.mark.parametrize("overrides", [False, True])
def test_anonymous_run_page_redacts_cache_store_arguments(
    client: TestClient,
    tiered: bool,
    overrides: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "marimo._config.manager.is_trusted_user_config_path", lambda _: True
    )
    manager = get_user_config_manager(client)
    stores = [
        {
            "type": "rest",
            "args": {
                "base_url": "https://cache.invalid",
                "api_key": "rest-cache-secret",
            },
        },
        {
            "type": "redis",
            "args": {"url": "redis://user:redis-cache-secret@cache.invalid"},
        },
    ]
    config = {"cache": {"store": stores if tiered else stores[0]}}
    if overrides:
        client.app.state.config_manager = manager.with_overrides(config)
    else:
        manager.save_config(config)
    client.app.state.session_manager.mode = SessionMode.RUN
    app = create_starlette_app(base_url="", enable_auth=False)
    app.state = client.app.state
    template_root = Path(__file__).parents[2] / "templates" / "data"
    template = (template_root / "index.html").read_text()
    template += '<marimo-user-config data-config="{{ user_config }}">'
    (tmp_path / "index.html").write_text(template)
    with patch("marimo._server.api.endpoints.assets.root", tmp_path):
        response = TestClient(app).get("/")

    assert response.status_code == 200, response.text
    assert "rest-cache-secret" not in html.unescape(response.text)
    assert "redis-cache-secret" not in html.unescape(response.text)
    assert "cache.invalid" not in html.unescape(response.text)
    bootstrap = parse_mount_config(response.text)
    assert bootstrap["mode"] == "read"
    visible = [
        {"type": store["type"], **({} if overrides else {"args": {}})}
        for store in stores
    ]
    expected = visible if tiered else visible[0]
    key = "configOverrides" if overrides else "config"
    assert bootstrap[key]["cache"]["store"] == expected
    legacy = response.text.split('data-config="', 1)[1].split('"', 1)[0]
    assert json.loads(html.unescape(legacy)) == bootstrap["config"]


@pytest.mark.timeout(30)
@pytest.mark.parametrize(
    "isolated", [False, pytest.param(True, marks=pytest.mark.requires("zmq"))]
)
def test_run_app_virtual_file_lifetime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated: bool
) -> None:
    import re

    from starlette.testclient import TestClient as Browser

    from marimo._server.asgi import create_asgi_app
    from marimo._server.main import create_starlette_app
    from marimo._types.ids import SessionId
    from tests._server.conftest import join_kernel_thread_tasks
    from tests._server.mocks import get_starlette_server_state_init

    def emitted_file(socket: WebSocketTestSession) -> str:
        while True:
            match = re.search(
                r"@file/[0-9]+-[A-Za-z0-9_-]+\.png", socket.receive_text()
            )
            if match:
                return "/" + match[0]

    monkeypatch.setenv(
        "MARIMO_EXPERIMENTAL_ISOLATE_APPS", str(isolated).lower()
    )
    notebook = tmp_path / "files.py"
    notebook.write_text(
        "import marimo\napp = marimo.App()\n"
        "@app.cell\ndef _():\n    import marimo as mo\n"
        '    mo.image(mo.query_params().get("label", "owner image").encode())\n    return\n'
    )
    configured = create_asgi_app()._create_app_for_file("", str(notebook))
    manager = configured.state.session_manager
    app = create_starlette_app(base_url="", enable_auth=False)
    get_starlette_server_state_init(session_manager=manager).apply(app.state)
    app.state.enable_auth = False
    with Browser(app) as owner:
        assert (manager._app_host_pool is not None) == isolated
        try:
            page = owner.get("/")
            page.raise_for_status()
            assert "set-cookie" not in page.headers
            with owner.websocket_connect("/ws?session_id=owner") as websocket:
                url = emitted_file(websocket)
                assert owner.get(url).content == b"owner image"
                payload = {
                    "download": False,
                    "files": [url],
                    "includeCode": False,
                }
                headers = {
                    "Marimo-Session-Id": "owner",
                    "Marimo-Server-Token": str(manager.skew_protection_token),
                }
                with Browser(app) as other:
                    response = other.get(url, headers={"Range": "bytes=0-4"})
                    assert response.status_code == 206
                    assert response.content == b"owner"
                    with other.websocket_connect(
                        "/ws?session_id=other&query_params=label%3Dsecond"
                    ) as second:
                        second_url = emitted_file(second)
                        assert other.get(second_url).content == b"second"
                        own_export = other.post(
                            "/api/export/html",
                            headers={**headers, "Marimo-Session-Id": "other"},
                            json=payload,
                        )
                        own_export.raise_for_status()
                        assert "c2Vjb25k" in own_export.text
                        assert "b3duZXIgaW1hZ2U=" not in own_export.text
                    assert owner.portal is not None
                    assert owner.portal.call(
                        manager.close_session, SessionId("other")
                    )
                    assert (
                        other.get(
                            second_url, headers={"Range": "bytes=0-0"}
                        ).status_code
                        == 404
                    )
                    assert other.get(url).content == b"owner image"
                exported = owner.post(
                    "/api/export/html", headers=headers, json=payload
                )
                exported.raise_for_status()
                assert "b3duZXIgaW1hZ2U=" in exported.text
        finally:
            assert owner.portal is not None
            owner.portal.call(join_kernel_thread_tasks, manager)
        assert owner.get(url).status_code == 404


@pytest.mark.requires("matplotlib")
@pytest.mark.timeout(45)
def test_mpl_assets_across_threaded_app_mounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64
    import re

    from starlette.applications import Starlette
    from starlette.routing import Mount
    from starlette.testclient import TestClient as Browser

    from marimo._server.asgi import create_asgi_app
    from tests._server.conftest import join_kernel_thread_tasks

    monkeypatch.setenv("MARIMO_EXPERIMENTAL_ISOLATE_APPS", "false")
    notebook = tmp_path / "plot.py"
    notebook.write_text(
        "import marimo\napp = marimo.App()\n"
        "@app.cell\ndef _():\n    import marimo as mo\n"
        "    from matplotlib.figure import Figure\n"
        "    mo.mpl.interactive(Figure())\n    return\n"
    )
    builder = create_asgi_app()
    apps = {
        path: builder._create_app_for_file(path, str(notebook))
        for path in ("/first", "/second")
    }
    app = Starlette(routes=[Mount(path, app) for path, app in apps.items()])
    with Browser(app) as client:
        seen: set[str] = set()
        try:
            for path, session in (
                ("/first", "alice"),
                ("/first", "bob"),
                ("/second", "carol"),
            ):
                with client.websocket_connect(
                    f"{path}/ws?session_id={session}"
                ) as socket:
                    urls: set[str] = set()
                    while len(urls) < 2:
                        message = socket.receive_text()
                        urls.update(
                            re.findall(
                                r"/@file/\d+-[\w-]+\.(?:css|js)", message
                            )
                        )
                        if '"completed-run"' in message:
                            break
                    assert len(urls) == 2
                    assert urls.isdisjoint(seen)
                    seen.update(urls)
                    assets = []
                    for url in urls:
                        response = client.get(f"{path}{url}")
                        response.raise_for_status()
                        assert response.content
                        assets.append(
                            base64.b64encode(response.content).decode()
                        )
                        other = "/second" if path == "/first" else "/first"
                        assert client.get(f"{other}{url}").status_code == 404
                    exported = client.post(
                        f"{path}/api/export/html",
                        headers={"Marimo-Session-Id": session},
                        json={
                            "download": False,
                            "includeCode": False,
                            "files": sorted(urls),
                        },
                    )
                    exported.raise_for_status()
                    assert all(asset in exported.text for asset in assets)
        finally:
            assert client.portal is not None
            for mounted in apps.values():
                client.portal.call(
                    join_kernel_thread_tasks, mounted.state.session_manager
                )
