# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from pathlib import Path
from textwrap import dedent
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import quote

import pytest

from marimo import App, __version__
from marimo._ast.app import InternalApp
from marimo._convert.markdown.flavor.base import MarkdownFlavorName
from marimo._dependencies.dependencies import DependencyManager
from marimo._export.requests import PDFExportRequest
from marimo._messaging.cell_output import CellChannel, CellOutput
from marimo._messaging.notebook import Transaction
from marimo._messaging.notebook.changes import SetCode
from marimo._messaging.notification import (
    CellNotification,
    ExecutionNotification,
)
from marimo._output.utils import uri_encode_component
from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand
from marimo._runtime.layout.layout import LayoutConfig
from marimo._schemas.export import (
    ExportAvailabilityResponse,
    ExportFormatAvailability,
    ExportSetupRequirement,
)
from marimo._schemas.export_options import (
    PDFExportOptions,
    ServerExportFormat,
)
from marimo._session.model import SessionMode
from marimo._session.notebook.file_manager import AppFileManager
from marimo._session.session import SessionImpl
from marimo._session.state.session_view import SessionView
from marimo._session.types import KernelManager
from marimo._session.virtual_files import SessionVirtualFiles
from marimo._templates import get_default_asset_url
from marimo._types.ids import CellId_t, SessionId
from marimo._utils.http import HTTPException
from marimo._utils.platform import is_windows
from tests._server.mocks import (
    get_session_manager,
    get_single_notebook_id,
    run_cells,
    token_header,
    with_read_session,
    with_session,
)
from tests._server.templates.utils import parse_mount_config
from tests.mocks import EDGE_CASE_FILENAMES, snapshotter

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from httpx import Response
    from starlette.testclient import TestClient

snapshot = snapshotter(__file__)

SESSION_ID = SessionId("session-123")
HEADERS = {
    "Marimo-Session-Id": SESSION_ID,
    **token_header("fake-token"),
}

CODE = uri_encode_component("import marimo as mo")


def _format_availability(
    export_format: ServerExportFormat,
    *,
    missing_packages: tuple[str, ...] = (),
    missing_setup: tuple[ExportSetupRequirement, ...] = (),
) -> ExportFormatAvailability:
    return ExportFormatAvailability(
        format=export_format,
        dependencies_available=not missing_packages and not missing_setup,
        missing_packages=list(missing_packages),
        missing_setup=list(missing_setup),
    )


def _availability(
    *formats: ExportFormatAvailability,
) -> ExportAvailabilityResponse:
    return ExportAvailabilityResponse(source="server", formats=list(formats))


def _install_export_requirements(
    client: TestClient,
    export_format: ServerExportFormat,
) -> Response:
    return client.post(
        "/api/export/requirements/install",
        headers=HEADERS,
        json={"format": export_format},
    )


def _ipynb_export_app() -> InternalApp:
    app = App()

    @app.cell()
    def result(x, y):
        z = x + y
        return (z,)

    @app.cell()
    def __():
        x = 1
        return (x,)

    @app.cell()
    def __():
        y = 1
        return (y,)

    return InternalApp(app)


def test_export_availability_requires_auth(client: TestClient) -> None:
    response = client.get("/api/export/availability")

    assert response.status_code == 401


def test_export_availability_reports_server_dependencies(
    client: TestClient,
) -> None:
    get_session_manager(client).mode = SessionMode.RUN
    probe = AsyncMock()
    with (
        patch.object(DependencyManager.nbformat, "has", return_value=False),
        patch.object(DependencyManager.nbconvert, "has", return_value=True),
        patch.object(DependencyManager.playwright, "has", return_value=True),
        patch(
            "marimo._export.dependencies._is_playwright_chromium_installed",
            new=probe,
        ),
    ):
        response = client.get(
            "/api/export/availability",
            headers=token_header(),
        )

    probe.assert_not_awaited()
    assert response.status_code == 200
    assert response.json() == {
        "source": "server",
        "formats": [
            {
                "format": "html",
                "dependenciesAvailable": True,
                "missingPackages": [],
                "missingSetup": [],
            },
            {
                "format": "markdown",
                "dependenciesAvailable": True,
                "missingPackages": [],
                "missingSetup": [],
            },
            {
                "format": "ipynb",
                "dependenciesAvailable": False,
                "missingPackages": ["nbformat"],
                "missingSetup": [],
            },
            {
                "format": "pdf",
                "dependenciesAvailable": False,
                "missingPackages": ["nbconvert[webpdf]"],
                "missingSetup": [],
            },
            {
                "format": "script",
                "dependenciesAvailable": True,
                "missingPackages": [],
                "missingSetup": [],
            },
        ],
    }


def test_export_availability_reports_available_pdf(
    client: TestClient,
) -> None:
    get_session_manager(client).mode = SessionMode.RUN
    probe = AsyncMock(return_value=True)
    with (
        patch.object(DependencyManager.nbformat, "has", return_value=True),
        patch.object(DependencyManager.nbconvert, "has", return_value=True),
        patch.object(DependencyManager.playwright, "has", return_value=True),
        patch(
            "marimo._export.dependencies._is_playwright_chromium_installed",
            new=probe,
        ),
    ):
        response = client.get(
            "/api/export/availability",
            headers=token_header(),
        )

    probe.assert_awaited_once_with()
    assert response.status_code == 200
    pdf = next(
        item for item in response.json()["formats"] if item["format"] == "pdf"
    )
    assert pdf == {
        "format": "pdf",
        "dependenciesAvailable": True,
        "missingPackages": [],
        "missingSetup": [],
    }


def test_export_availability_reports_missing_pdf_setup(
    client: TestClient,
) -> None:
    get_session_manager(client).mode = SessionMode.RUN
    with (
        patch.object(DependencyManager.nbformat, "has", return_value=True),
        patch.object(DependencyManager.nbconvert, "has", return_value=True),
        patch.object(DependencyManager.playwright, "has", return_value=True),
        patch(
            "marimo._export.dependencies._is_playwright_chromium_installed",
            new=AsyncMock(return_value=False),
        ),
        patch(
            "marimo._export.dependencies.get_playwright_chromium_setup_commands",
            return_value=["uv run playwright install chromium"],
        ),
    ):
        response = client.get(
            "/api/export/availability",
            headers=token_header(),
        )

    assert response.status_code == 200
    pdf = next(
        item for item in response.json()["formats"] if item["format"] == "pdf"
    )
    assert pdf == {
        "format": "pdf",
        "dependenciesAvailable": False,
        "missingPackages": [],
        "missingSetup": [
            {
                "name": "playwright-chromium",
                "command": "uv run playwright install chromium",
            }
        ],
    }


def test_export_availability_handles_pdf_setup_probe_failure(
    client: TestClient,
) -> None:
    get_session_manager(client).mode = SessionMode.RUN
    error = RuntimeError("driver failed")
    with (
        patch.object(DependencyManager.nbformat, "has", return_value=True),
        patch.object(DependencyManager.nbconvert, "has", return_value=True),
        patch.object(DependencyManager.playwright, "has", return_value=True),
        patch(
            "marimo._export.dependencies._is_playwright_chromium_installed",
            new=AsyncMock(side_effect=error),
        ),
        patch(
            "marimo._export.dependencies.get_playwright_chromium_setup_commands",
            return_value=["uv run playwright install chromium"],
        ),
        patch("marimo._export.dependencies.LOGGER.warning") as warning,
    ):
        response = client.get(
            "/api/export/availability",
            headers=token_header(),
        )

    assert response.status_code == 200
    pdf = next(
        item for item in response.json()["formats"] if item["format"] == "pdf"
    )
    assert pdf["dependenciesAvailable"] is False
    assert pdf["missingSetup"] == [
        {
            "name": "playwright-chromium",
            "command": "uv run playwright install chromium",
        }
    ]
    warning.assert_called_once_with(
        "Failed to check whether Playwright Chromium is installed",
        exc_info=error,
    )


@with_session(SESSION_ID)
def test_install_export_requirements_resolves_server_requirements(
    client: TestClient,
) -> None:
    setup = ExportSetupRequirement(
        name="playwright-chromium",
        command="uv run playwright install chromium",
    )
    install_packages = AsyncMock()

    async def assert_packages_installed_first(requirement: str) -> None:
        assert requirement == "playwright-chromium"
        install_packages.assert_awaited_once_with({"nbconvert[webpdf]": ""})

    install_setup = AsyncMock(side_effect=assert_packages_installed_first)
    refreshed = _availability(
        _format_availability("ipynb"),
        _format_availability("pdf"),
    )

    with (
        patch(
            "marimo._server.api.endpoints.export._get_export_format_availability",
            new=AsyncMock(
                side_effect=[
                    _format_availability(
                        "pdf",
                        missing_packages=("nbconvert[webpdf]",),
                    ),
                    _format_availability(
                        "pdf",
                        missing_setup=(setup,),
                    ),
                ]
            ),
        ),
        patch(
            "marimo._server.api.endpoints.export.install_packages_on_server",
            new=install_packages,
        ),
        patch(
            "marimo._server.api.endpoints.export.install_export_setup",
            new=install_setup,
        ),
        patch(
            "marimo._server.api.endpoints.export._get_export_availability",
            new=AsyncMock(return_value=refreshed),
        ),
    ):
        response = _install_export_requirements(client, "pdf")

    assert response.status_code == 200, response.text
    install_setup.assert_awaited_once_with("playwright-chromium")
    assert all(
        item["dependenciesAvailable"] for item in response.json()["formats"]
    )


@with_session(SESSION_ID)
def test_install_export_requirements_is_idempotent(
    client: TestClient,
) -> None:
    install_packages = AsyncMock()
    install_setup = AsyncMock()
    with (
        patch(
            "marimo._server.api.endpoints.export._get_export_format_availability",
            new=AsyncMock(return_value=_format_availability("markdown")),
        ),
        patch(
            "marimo._server.api.endpoints.export.install_packages_on_server",
            new=install_packages,
        ),
        patch(
            "marimo._server.api.endpoints.export.install_export_setup",
            new=install_setup,
        ),
        patch(
            "marimo._server.api.endpoints.export._get_export_availability",
            new=AsyncMock(
                return_value=_availability(_format_availability("markdown"))
            ),
        ),
    ):
        response = _install_export_requirements(client, "markdown")

    assert response.status_code == 200, response.text
    install_packages.assert_not_awaited()
    install_setup.assert_not_awaited()


@with_session(SESSION_ID)
def test_install_export_requirements_fails_when_unresolved(
    client: TestClient,
) -> None:
    install_packages = AsyncMock()
    missing = _format_availability("ipynb", missing_packages=("nbformat",))
    with (
        patch(
            "marimo._server.api.endpoints.export._get_export_format_availability",
            new=AsyncMock(return_value=missing),
        ),
        patch(
            "marimo._server.api.endpoints.export.install_packages_on_server",
            new=install_packages,
        ),
        patch(
            "marimo._server.api.endpoints.export._get_export_availability",
            new=AsyncMock(return_value=_availability(missing)),
        ),
    ):
        response = _install_export_requirements(client, "ipynb")

    assert response.status_code == 500
    assert response.json() == {
        "detail": (
            "Failed to install requirements for IPYNB export. "
            "Check the server logs."
        )
    }
    install_packages.assert_awaited_once_with({"nbformat": ""})


@with_session(SESSION_ID)
def test_install_export_requirements_enforces_consumer_capability(
    client: TestClient,
) -> None:
    install_packages = AsyncMock()
    install_setup = AsyncMock()
    with (
        patch(
            "marimo._server.api.endpoints.export.enforce_consumer_capability",
            side_effect=HTTPException(status_code=403, detail="read-only"),
        ),
        patch(
            "marimo._server.api.endpoints.export.install_packages_on_server",
            new=install_packages,
        ),
        patch(
            "marimo._server.api.endpoints.export.install_export_setup",
            new=install_setup,
        ),
    ):
        response = _install_export_requirements(client, "pdf")

    assert response.status_code == 403, response.text
    install_packages.assert_not_awaited()
    install_setup.assert_not_awaited()


@with_session(SESSION_ID)
def test_export_html(client: TestClient) -> None:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = "test.py"
    with patch.object(
        session.app_file_manager,
        "read_layout_config",
        return_value=LayoutConfig(type="slides", data={"deck": {}}),
    ):
        response = client.post(
            "/api/export/html",
            headers={**HEADERS, "Origin": "localhost"},
            json={
                "download": False,
                "files": [],
                "includeCode": True,
            },
        )
        current_layout_response = client.post(
            "/api/export/html",
            headers=HEADERS,
            json={
                "download": False,
                "files": [],
                "includeCode": True,
                "layout": None,
            },
        )

    body = response.text
    assert '<marimo-code hidden=""></marimo-code>' not in body
    assert CODE in body
    assert (
        response.headers["content-disposition"]
        == "inline; filename*=UTF-8''test.html"
    )
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    exposed_headers = response.headers["access-control-expose-headers"].lower()
    assert "content-disposition" in exposed_headers
    assert parse_mount_config(response.text)["layout"] == {
        "type": "slides",
        "data": {"deck": {}},
    }
    assert current_layout_response.status_code == 200
    assert parse_mount_config(current_layout_response.text)["layout"] is None


@with_session(SESSION_ID)
def test_export_html_skew_protection(client: TestClient) -> None:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = "test.py"
    response = client.post(
        "/api/export/html",
        headers={
            **HEADERS,
            "Marimo-Server-Token": "old-skew-id",
        },
        json={
            "download": False,
            "files": [],
            "includeCode": True,
        },
    )
    assert response.status_code == 401
    assert response.json() == {"error": "Invalid server token"}


@with_session(SESSION_ID)
def test_export_html_no_code(client: TestClient) -> None:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = "test.py"
    response = client.post(
        "/api/export/html",
        headers=HEADERS,
        json={
            "download": False,
            "files": [],
            "includeCode": False,
        },
    )
    body = response.text
    assert '<marimo-code hidden=""></marimo-code>' in body
    assert CODE not in body


@with_session(SESSION_ID)
def test_export_html_file_not_found(client: TestClient) -> None:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = "test.py"
    response = client.post(
        "/api/export/html",
        headers=HEADERS,
        json={
            "download": False,
            "files": ["/test-10.csv"],
            "includeCode": True,
        },
    )
    assert response.status_code == 200
    assert "<marimo-code hidden=" in response.text


# Read session with include_code=True allows code to be included
@with_read_session(SESSION_ID, include_code=True)
def test_export_html_with_code_in_read_with_include_code(
    client: TestClient,
) -> None:
    """Test that HTML export includes code in run mode when include_code=True."""
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = "test.py"
    response = client.post(
        "/api/export/html",
        headers=HEADERS,
        json={
            "download": False,
            "files": [],
            "includeCode": True,
        },
    )
    body = response.text
    # Code should be included when include_code=True
    assert '<marimo-code hidden=""></marimo-code>' not in body
    assert CODE in body


# Read session without include_code forces empty code
@with_read_session(SESSION_ID, include_code=False)
def test_export_html_no_code_in_read(client: TestClient) -> None:
    """Test that HTML export excludes code in run mode when include_code=False."""
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = "test.py"
    # Even if request asks for code, it should be denied
    response = client.post(
        "/api/export/html",
        headers=HEADERS,
        json={
            "download": False,
            "files": [],
            "includeCode": True,
        },
    )
    body = response.text
    assert '<marimo-code hidden=""></marimo-code>' in body
    assert CODE not in body

    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = "test.py"
    response = client.post(
        "/api/export/html",
        headers=HEADERS,
        json={
            "download": False,
            "files": [],
            "includeCode": False,
        },
    )
    body = response.text
    assert '<marimo-code hidden=""></marimo-code>' in body
    assert CODE not in body


@with_session(SESSION_ID)
def test_export_script(client: TestClient) -> None:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = "test.py"

    response = client.post(
        "/api/export/script",
        headers={**HEADERS, "Origin": "localhost"},
        json={
            "download": False,
        },
    )
    assert response.status_code == 200
    assert f'__generated_with = "{__version__}"' in response.text
    assert "# %%\nimport marimo as mo" in response.text
    assert "app = marimo.App" not in response.text
    assert "@app.cell" not in response.text
    assert "app.run()" not in response.text
    assert (
        response.headers["content-disposition"]
        == "inline; filename*=UTF-8''test.script.py"
    )
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    exposed_headers = response.headers["access-control-expose-headers"].lower()
    assert "content-disposition" in exposed_headers


@with_session(SESSION_ID)
def test_export_script_uses_unnamed_filename(client: TestClient) -> None:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = None

    response = client.post(
        "/api/export/script",
        headers=HEADERS,
        json={
            "download": False,
        },
    )

    assert response.status_code == 200
    assert (
        response.headers["content-disposition"]
        == "inline; filename*=UTF-8''notebook.script.py"
    )


@with_session(SESSION_ID)
def test_export_script_uses_topological_order(
    client: TestClient,
    *,
    temp_marimo_file: str,
) -> None:
    Path(temp_marimo_file).write_text(
        dedent(
            """
            import marimo

            app = marimo.App()

            @app.cell
            def _(x):
                y = x + 1
                return (y,)

            @app.cell
            def _():
                x = 1
                return (x,)

            if __name__ == "__main__":
                app.run()
            """
        ),
        encoding="utf-8",
    )
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager = AppFileManager(temp_marimo_file)

    response = client.post(
        "/api/export/script",
        headers=HEADERS,
        json={
            "download": False,
        },
    )

    assert response.status_code == 200
    assert response.text.index("x = 1") < response.text.index("y = x + 1")


@with_session(SESSION_ID)
def test_export_script_rejects_async_notebook(
    client: TestClient,
) -> None:
    app = App()

    @app.cell()
    async def _():
        import asyncio

        await asyncio.sleep(0)

    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.app = InternalApp(app)

    response = client.post(
        "/api/export/script",
        headers=HEADERS,
        json={"download": False},
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": "Cannot export a notebook with async code to a flat script"
    }


@pytest.mark.xfail(reason="flakey", strict=False)
@with_session(SESSION_ID)
def test_export_markdown(client: TestClient) -> None:
    response = client.post(
        "/api/export/markdown",
        headers=HEADERS,
        json={
            "download": False,
        },
    )
    assert response.status_code == 200
    assert f"marimo-version: {__version__}" in response.text
    assert "```python {.marimo}" in response.text
    # Check that the Content-Disposition header has the correct .md extension
    assert "Content-Disposition" in response.headers
    # The temp file has .py extension, should be converted to .md
    assert re.match(
        r"filename=.*\.md", response.headers["Content-Disposition"]
    )


@with_session(SESSION_ID)
def test_export_markdown_uses_current_session_state(
    client: TestClient,
) -> None:
    app = App()

    @app.cell()
    def _():
        current_session_value = "unsaved"
        return (current_session_value,)

    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.app = InternalApp(app)

    response = client.post(
        "/api/export/markdown",
        headers=HEADERS,
        json={
            "download": False,
        },
    )

    assert response.status_code == 200
    assert 'current_session_value = "unsaved"' in response.text


@with_session(SESSION_ID)
def test_export_markdown_uses_qmd_filename(
    client: TestClient, *, temp_marimo_file: str
) -> None:
    qmd_path = Path(temp_marimo_file).with_suffix(".qmd")
    qmd_path.write_text("```{marimo .python}\nx = 1\n```", encoding="utf-8")
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = str(qmd_path)

    response = client.post(
        "/api/export/markdown",
        headers=HEADERS,
        json={
            "download": False,
        },
    )

    assert response.status_code == 200
    assert "```{marimo .python" in response.text
    assert response.headers["Content-Disposition"].startswith("inline;")
    assert qmd_path.name in response.headers["Content-Disposition"]
    assert response.headers["Content-Type"] == "text/plain; charset=utf-8"


@with_session(SESSION_ID)
def test_export_markdown_uses_requested_flavor(
    client: TestClient,
    *,
    temp_marimo_file: str,
) -> None:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = temp_marimo_file

    cases: list[tuple[MarkdownFlavorName, str, str]] = [
        ("pymdown", ".md", "```python {.marimo}"),
        ("qmd", ".qmd", "```{marimo .python"),
        ("mystmd", ".myst.md", "```{marimo} python"),
        ("mdx", ".mdx", "```python marimo"),
    ]
    for flavor, expected_suffix, expected_fence in cases:
        response = client.post(
            "/api/export/markdown",
            headers=HEADERS,
            json={
                "download": False,
                "flavor": flavor,
            },
        )

        expected_filename = f"{Path(temp_marimo_file).stem}{expected_suffix}"
        assert response.status_code == 200
        assert expected_fence in response.text
        assert (
            response.headers["Content-Disposition"]
            == f"inline; filename*=UTF-8''{expected_filename}"
        )
        assert response.headers["Content-Type"] == "text/plain; charset=utf-8"


@pytest.mark.skipif(
    not DependencyManager.nbformat.has(), reason="nbformat not installed"
)
@with_session(SESSION_ID)
def test_export_ipynb(client: TestClient) -> None:
    response = client.post(
        "/api/export/ipynb",
        headers=HEADERS,
        json={
            "download": False,
        },
    )
    assert response.status_code == 200
    ipynb_json = json.loads(response.text)
    assert "cells" in ipynb_json
    assert ipynb_json["nbformat"] == 4
    assert response.headers["content-disposition"].startswith(
        "inline; filename*=UTF-8''"
    )
    assert response.headers["content-disposition"].endswith(".ipynb")
    assert response.headers["content-type"] == "text/plain; charset=utf-8"


@pytest.mark.skipif(
    not DependencyManager.nbformat.has(), reason="nbformat not installed"
)
@with_session(SESSION_ID)
def test_export_ipynb_uses_requested_sort_mode(client: TestClient) -> None:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.app = _ipynb_export_app()

    top_down = ["z = x + y", "x = 1", "y = 1"]
    topological = ["x = 1", "y = 1", "z = x + y"]
    cases = [
        ({"download": False}, top_down),
        ({"download": False, "sortMode": "top-down"}, top_down),
        ({"download": False, "sortMode": "topological"}, topological),
    ]

    for request_body, expected_sources in cases:
        response = client.post(
            "/api/export/ipynb",
            headers=HEADERS,
            json=request_body,
        )

        assert response.status_code == 200
        cells = json.loads(response.text)["cells"]
        assert ["".join(cell["source"]) for cell in cells] == expected_sources


@pytest.mark.skipif(
    not DependencyManager.nbformat.has(), reason="nbformat not installed"
)
@with_session(SESSION_ID)
def test_export_ipynb_selects_current_session_outputs(
    client: TestClient,
) -> None:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    app = _ipynb_export_app()
    session.app_file_manager.app = app

    output_cell_id = next(
        cell_data.cell_id
        for cell_data in app.cell_manager.cell_data()
        if cell_data.code == "x = 1"
    )
    session.session_view.add_notification(
        CellNotification(
            cell_id=output_cell_id,
            output=CellOutput(
                channel=CellChannel.OUTPUT,
                mimetype="text/plain",
                data="current output",
            ),
        )
    )

    current_output = [
        {
            "data": {"text/plain": ["current output"]},
            "metadata": {},
            "output_type": "display_data",
        }
    ]
    cases = [
        ({"download": False}, current_output),
        ({"download": False, "includeOutputs": True}, current_output),
        ({"download": False, "includeOutputs": False}, []),
    ]

    for request_body, expected_outputs in cases:
        response = client.post(
            "/api/export/ipynb",
            headers=HEADERS,
            json=request_body,
        )

        assert response.status_code == 200
        cells = json.loads(response.text)["cells"]
        output_cell = next(
            cell for cell in cells if "".join(cell["source"]) == "x = 1"
        )
        assert output_cell["outputs"] == expected_outputs


@pytest.mark.skipif(
    not DependencyManager.nbformat.has(), reason="nbformat not installed"
)
@with_session(SESSION_ID)
def test_ipynb_rerun_exports_only_the_display_for_its_source(
    client: TestClient,
) -> None:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    app = InternalApp(App())
    cell = CellId_t("test")
    app.cell_manager.register_cell(cell, "1+1", None)
    session.app_file_manager.app = app
    view = session.session_view
    view.add_notification(
        ExecutionNotification("first", cell, "run", "planned", code="1+1")
    )
    view.add_notification(
        CellNotification(
            cell,
            execution_id="first",
            output=CellOutput(CellChannel.OUTPUT, "text/plain", "2"),
        )
    )
    for code in ("1+1", "3+3"):
        app.cell_manager.document.apply(
            Transaction(changes=(SetCode(cell, code),), source="test")
        )
        view.add_control_request(
            ExecuteCellsCommand([ExecuteCellCommand(cell, code)])
        )
        view.add_notification(
            ExecutionNotification(code, cell, "run", "planned", code=code)
        )
        view.add_notification(
            CellNotification(
                cell, execution_id=code, console=CellOutput.stdout("waiting")
            )
        )
        response = client.post(
            "/api/export/ipynb",
            headers=HEADERS,
            json={"download": False, "includeOutputs": True},
        )
        assert response.status_code == 200
        [exported] = json.loads(response.text)["cells"]
        assert "".join(exported["source"]) == code
        assert [
            row["data"]["text/plain"]
            for row in exported["outputs"]
            if row["output_type"] == "display_data"
        ] == ([["2"]] if code == "1+1" else [])
        assert [
            row["text"]
            for row in exported["outputs"]
            if row["output_type"] == "stream"
        ] == [["waiting"]]


@with_read_session(SESSION_ID)
def test_other_exports_dont_work_in_read(client: TestClient) -> None:
    response = client.post(
        "/api/export/markdown",
        headers=HEADERS,
        json={
            "download": False,
        },
    )
    assert response.status_code == 401
    response = client.post(
        "/api/export/script",
        headers=HEADERS,
        json={
            "download": False,
        },
    )
    assert response.status_code == 401
    response = client.post(
        "/api/export/ipynb",
        headers=HEADERS,
        json={
            "download": False,
        },
    )
    assert response.status_code == 401


@pytest.fixture
def export_session(client: TestClient, temp_marimo_file: str) -> SessionImpl:
    """Keep cached exports stable until the test changes the session."""
    manager = get_session_manager(client)
    session = SessionImpl(
        initialization_id=temp_marimo_file,
        session_consumer=None,
        session_view=SessionView(),
        kernel_manager=Mock(spec=KernelManager, kernel_task=None),
        app_file_manager=AppFileManager(temp_marimo_file),
        config_manager=manager.config_manager,
        ttl_seconds=None,
        extensions=[SessionVirtualFiles(manager._virtual_files)],
    )
    manager._repository.add_sync(SESSION_ID, session)
    return session


def test_auto_export_html(
    client: TestClient, temp_marimo_file: str, export_session: SessionImpl
) -> None:
    export_session.session_view.add_notification(
        CellNotification(
            cell_id=CellId_t("new_cell"),
            output=CellOutput(
                data="hello",
                mimetype="text/plain",
                channel=CellChannel.OUTPUT,
            ),
        )
    )
    cell_id = export_session.document.cell_ids[0]
    export_session.document.apply(
        Transaction(
            changes=(
                SetCode(
                    cell_id=cell_id,
                    code='live_value = "export-current-session"',
                ),
            ),
            source="frontend",
        )
    )

    # Use a built template so the exporter has relative asset URLs to rewrite.
    template = (
        Path(__file__).parents[2] / "templates" / "data" / "index.html"
    ).read_text(encoding="utf-8")

    def auto_export(**overrides: object) -> Response:
        with patch(
            "marimo._export.exporter.get_html_contents", return_value=template
        ):
            return client.post(
                "/api/export/auto_export/html",
                headers=HEADERS,
                json={
                    "download": False,
                    "files": [],
                    "includeCode": True,
                    **overrides,
                },
            )

    response = auto_export()
    assert response.status_code == 200
    assert response.json() == {"success": True}
    snapshot_path = (
        Path(temp_marimo_file).parent / "__marimo__" / "notebook.html"
    )
    exported_html = snapshot_path.read_text(encoding="utf-8")
    assert "export-current-session" in exported_html
    assert f'src="{get_default_asset_url()}/' in exported_html
    assert auto_export().status_code == 304

    with patch.object(
        client.app.state,
        "asset_url",
        "https://hub.example/{version}",
        create=True,
    ):
        assert auto_export().status_code == 200
        exported_html = snapshot_path.read_text(encoding="utf-8")
        assert f'src="https://hub.example/{__version__}/' in exported_html
        assert get_default_asset_url() not in exported_html
        assert auto_export(assetUrl=None).status_code == 304

        explicit_url = "https://other.example"
        assert auto_export(assetUrl=explicit_url).status_code == 200
        exported_html = snapshot_path.read_text(encoding="utf-8")
        assert f'src="{explicit_url}/' in exported_html
        assert "https://hub.example/" not in exported_html
        assert auto_export(assetUrl=explicit_url).status_code == 304

    assert auto_export().status_code == 200
    slides = {"type": "slides", "data": {}}
    assert auto_export(layout=slides).status_code == 200
    assert auto_export(layout=slides).status_code == 304


@pytest.fixture
def deferred_exports(
    monkeypatch: pytest.MonkeyPatch,
) -> list[Callable[[], Awaitable[None]]]:
    tasks: list[Callable[[], Awaitable[None]]] = []

    class DeferredBackgroundTask:
        def __init__(self, task: Callable[[], Awaitable[None]]) -> None:
            tasks.append(task)

        async def __call__(self) -> None:
            return

    monkeypatch.setattr(
        "marimo._server.api.endpoints.export.BackgroundTask",
        DeferredBackgroundTask,
    )
    return tasks


def test_background_html_uses_live_session_files(
    client: TestClient,
    temp_marimo_file: str,
    export_session: SessionImpl,
    deferred_exports: list[Callable[[], Awaitable[None]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from marimo._runtime.virtual_file.storage import (
        FileRegistration,
        InMemoryStorage,
        VirtualFileStorageManager,
    )

    files = export_session.extensions.get(SessionVirtualFiles)
    assert files is not None
    storage = InMemoryStorage()
    monkeypatch.setattr(VirtualFileStorageManager(), "storage", storage)
    for name in ("owner", "revoked", "unregistered"):
        storage.store(name + ".txt", name.encode())
    files.apply(FileRegistration("owner.txt", 5, False))
    files.apply(FileRegistration("revoked.txt", 7, False))
    export_session.session_view.add_notification(
        CellNotification(
            cell_id=CellId_t("new_cell"), output=CellOutput.stdout("hello")
        )
    )
    response = client.post(
        "/api/export/auto_export/html",
        headers=HEADERS,
        json={
            "download": False,
            "includeCode": False,
            "files": [
                "/@file/5-owner.txt",
                "/@file/1-owner.txt",
                "/@file/7-revoked.txt",
                "/@file/12-unregistered.txt",
            ],
        },
    )
    response.raise_for_status()
    files.apply(FileRegistration("revoked.txt", None, False))
    (task,) = deferred_exports
    asyncio.run(task())
    html = (
        Path(temp_marimo_file).parent / "__marimo__" / "notebook.html"
    ).read_text(encoding="utf-8")
    assert '"/@file/5-owner.txt"' in html
    assert "b3duZXI=" in html
    for missing in ("1-owner.txt", "7-revoked.txt", "12-unregistered.txt"):
        assert missing not in html


def test_auto_export_html_skips_a_renamed_notebook(
    client: TestClient,
    temp_marimo_file: str,
    export_session: SessionImpl,
    deferred_exports: list[Callable[[], Awaitable[None]]],
) -> None:
    export_session.session_view.add_notification(
        CellNotification(
            cell_id=CellId_t("new_cell"),
            output=CellOutput.stdout("hello"),
        )
    )

    response = client.post(
        "/api/export/auto_export/html",
        headers=HEADERS,
        json={"download": False, "files": [], "includeCode": True},
    )
    assert response.status_code == 200
    assert len(deferred_exports) == 1

    old_export = Path(temp_marimo_file).parent / "__marimo__" / "notebook.html"
    export_session.app_file_manager.filename = str(
        Path(temp_marimo_file).with_name("renamed.py")
    )
    asyncio.run(deferred_exports[0]())

    assert not old_export.exists()


def test_auto_export_html_no_code(
    client: TestClient, temp_marimo_file: str, export_session: SessionImpl
) -> None:
    export_session.session_view.add_notification(
        CellNotification(
            cell_id=CellId_t("new_cell"),
            output=None,
            console=[CellOutput.stdout("hello")],
        )
    )

    response = client.post(
        "/api/export/auto_export/html",
        headers=HEADERS,
        json={
            "download": False,
            "files": [],
            "includeCode": False,
        },
    )
    assert response.status_code == 200
    assert response.json() == {"success": True}

    response = client.post(
        "/api/export/auto_export/html",
        headers=HEADERS,
        json={
            "download": False,
            "files": [],
            "includeCode": False,
        },
    )
    # Not modified response
    assert response.status_code == 304

    # Assert __marimo__ file is created
    assert os.path.exists(
        os.path.join(os.path.dirname(temp_marimo_file), "__marimo__")
    )


def test_auto_export_html_no_operations(
    client: TestClient, export_session: SessionImpl
) -> None:
    assert export_session.session_view.is_empty()

    response = client.post(
        "/api/export/auto_export/html",
        headers=HEADERS,
        json={
            "download": False,
            "files": [],
            "includeCode": True,
        },
    )
    # Not modified response
    assert response.status_code == 304


@pytest.mark.usefixtures("export_session")
def test_auto_export_markdown(
    client: TestClient, *, temp_marimo_file: str
) -> None:
    response = client.post(
        "/api/export/auto_export/markdown",
        headers=HEADERS,
        json={
            "download": False,
        },
    )
    assert response.status_code == 200
    assert response.json() == {"success": True}

    response = client.post(
        "/api/export/auto_export/markdown",
        headers=HEADERS,
        json={
            "download": False,
        },
    )
    # Not modified response
    assert response.status_code == 304

    # Assert __marimo__ file is created
    assert os.path.exists(
        os.path.join(os.path.dirname(temp_marimo_file), "__marimo__")
    )


@pytest.mark.skipif(
    not DependencyManager.nbformat.has(), reason="nbformat not installed"
)
@pytest.mark.usefixtures("export_session")
def test_auto_export_ipynb(
    client: TestClient, *, temp_marimo_file: str
) -> None:
    response = client.post(
        "/api/export/auto_export/ipynb",
        headers=HEADERS,
        json={
            "download": False,
        },
    )
    assert response.status_code == 200
    assert response.json() == {"success": True}

    response = client.post(
        "/api/export/auto_export/ipynb",
        headers=HEADERS,
        json={
            "download": False,
        },
    )
    # Not modified response
    assert response.status_code == 304

    # Assert __marimo__ file is created
    assert os.path.exists(
        os.path.join(os.path.dirname(temp_marimo_file), "__marimo__")
    )


@with_session(SESSION_ID)
def test_auto_export_ipynb_missing_nbformat_notifies_once(
    client: TestClient, *, temp_marimo_file: str
) -> None:
    """Missing-nbformat alert fires at most once per session."""
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = temp_marimo_file

    with (
        patch.object(
            DependencyManager.nbformat,
            "has",
            return_value=False,
        ),
        patch(
            "marimo._server.api.endpoints.export.notify_server_missing_packages"
        ) as mock_notify,
    ):
        # First call should notify.
        response = client.post(
            "/api/export/auto_export/ipynb",
            headers=HEADERS,
            json={"download": False},
        )
        assert response.status_code == 304
        mock_notify.assert_called_once_with(session, SESSION_ID, ["nbformat"])

        # Reset the export guard to exercise package notification deduplication.
        session.session_view.needs_export = lambda _: True
        response = client.post(
            "/api/export/auto_export/ipynb",
            headers=HEADERS,
            json={"download": False},
        )
        assert response.status_code == 304
        assert mock_notify.call_count == 1


@pytest.mark.skipif(
    not DependencyManager.nbformat.has() or is_windows(),
    reason="nbformat not installed or on Windows",
)
@pytest.mark.flaky(reruns=3)
@with_session(SESSION_ID)
def test_auto_export_ipynb_with_new_cell(
    client: TestClient, *, temp_marimo_file: str
) -> None:
    """Test that auto-exporting to ipynb works after creating and running a new cell.

    This test addresses the bug in https://github.com/marimo-team/marimo/issues/3992
    where cell ID inconsistency causes KeyError when auto-exporting as ipynb.
    """
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = temp_marimo_file

    # The editor creates the cell in the document, then runs it.
    create_cell_response = run_cells(
        client,
        get_single_notebook_id(client),
        {"new_cell": "3.14"},
        headers=HEADERS,
    )
    assert create_cell_response.status_code == 202

    time.sleep(0.5)

    # Clean up the marimo directory
    marimo_dir = Path(temp_marimo_file).parent / "__marimo__"
    shutil.rmtree(marimo_dir, ignore_errors=True)

    # Verify the cell output is correct
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session

    # Wait for the cell operation to be created
    timeout = 2
    start = time.time()
    cell_notification = None
    while time.time() - start < timeout:
        if "new_cell" not in session.session_view.cell_notifications:
            time.sleep(0.1)
            continue
        cell_notification = session.session_view.cell_notifications["new_cell"]
        if (
            cell_notification.output is not None
            and cell_notification.output.data
        ):
            break
    assert cell_notification
    assert cell_notification.output is not None
    assert "3.14" in cell_notification.output.data

    # Now attempt to auto-export as ipynb
    export_response = client.post(
        "/api/export/auto_export/ipynb",
        headers=HEADERS,
        json={
            "download": False,
        },
    )
    assert export_response.status_code == 200
    assert export_response.json() == {"success": True}

    # Verify the exported file exists
    assert marimo_dir.exists()

    # Verify the ipynb file exists
    filename = Path(temp_marimo_file).name.replace(".py", ".ipynb")
    ipynb_path = marimo_dir / filename

    # Wait for the ipynb file to be created
    time.sleep(0.2)
    cells = json.loads(ipynb_path.read_text())["cells"]
    cell = next(cell for cell in cells if cell["id"] == "new_cell")
    assert "".join(cell["source"]) == "3.14"
    assert "<pre class='text-xs'>3.14</pre>" in "".join(
        cell["outputs"][0]["data"]["text/html"]
    )


@with_session(SESSION_ID)
def test_export_html_with_script_config(client: TestClient) -> None:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.config_manager = session.config_manager.with_overrides(
        {"display": {"code_editor_font_size": 999}}
    )
    response = client.post(
        "/api/export/html",
        headers=HEADERS,
        json={
            "download": False,
            "files": [],
            "includeCode": False,
        },
    )
    body = response.text
    assert '"code_editor_font_size": 999' in body


@with_session(SESSION_ID)
def test_auto_export_html_unnamed_file(client: TestClient) -> None:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    # Ensure the file is unnamed
    session.app_file_manager.filename = None

    response = client.post(
        "/api/export/auto_export/html",
        headers=HEADERS,
        json={
            "download": False,
            "files": [],
            "includeCode": True,
        },
    )

    # Should return 400 Bad Request when file is unnamed
    assert response.status_code == 400
    assert "File must have a name before exporting" in response.text


@with_session(SESSION_ID)
def test_export_html_unnamed_file(client: TestClient) -> None:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    # Ensure the file is unnamed
    session.app_file_manager.filename = None

    response = client.post(
        "/api/export/html",
        headers=HEADERS,
        json={
            "download": False,
            "files": [],
            "includeCode": True,
        },
    )

    # Should return 400 Bad Request when file is unnamed
    assert response.status_code == 400
    assert "File must have a name before exporting" in response.text


@with_session(SESSION_ID)
def test_export_html_download_edge_case_filenames(client: TestClient) -> None:
    """Test that HTML export with download=True works for non-ASCII filenames."""
    for filename in EDGE_CASE_FILENAMES:
        session = get_session_manager(client).get_session(SESSION_ID)
        assert session
        session.app_file_manager.filename = filename
        response = client.post(
            "/api/export/html",
            headers=HEADERS,
            json={
                "download": True,
                "files": [],
                "includeCode": True,
            },
        )
        assert response.status_code == 200, f"Failed for filename: {filename}"
        assert "Content-Disposition" in response.headers
        assert "attachment" in response.headers["Content-Disposition"]


@with_session(SESSION_ID)
def test_export_script_download_edge_case_filenames(
    client: TestClient,
) -> None:
    """Test that script export with download=True works for non-ASCII filenames."""
    for filename in EDGE_CASE_FILENAMES:
        session = get_session_manager(client).get_session(SESSION_ID)
        assert session
        session.app_file_manager.filename = filename
        response = client.post(
            "/api/export/script",
            headers=HEADERS,
            json={
                "download": True,
            },
        )
        assert response.status_code == 200, f"Failed for filename: {filename}"
        encoded_filename = quote(
            f"{Path(filename).stem}.script.py",
            safe="",
        )
        assert (
            response.headers["Content-Disposition"]
            == f"attachment; filename*=UTF-8''{encoded_filename}"
        )


@pytest.mark.skipif(
    not DependencyManager.nbformat.has(), reason="nbformat not installed"
)
@with_session(SESSION_ID)
def test_export_ipynb_download_edge_case_filenames(
    client: TestClient,
) -> None:
    """Test that ipynb export with download=True works for non-ASCII filenames."""
    for filename in EDGE_CASE_FILENAMES:
        session = get_session_manager(client).get_session(SESSION_ID)
        assert session
        session.app_file_manager.filename = filename
        response = client.post(
            "/api/export/ipynb",
            headers=HEADERS,
            json={
                "download": True,
            },
        )
        assert response.status_code == 200, f"Failed for filename: {filename}"
        assert "Content-Disposition" in response.headers
        assert "attachment" in response.headers["Content-Disposition"]


@with_session(SESSION_ID)
def test_update_cell_outputs_new_cell(client: TestClient) -> None:
    """Test updating cell outputs for a cell with no existing output."""
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session

    # Create a cell notification without output
    cell_id = CellId_t("test_cell")
    session.session_view.cell_notifications[cell_id] = CellNotification(
        cell_id=cell_id,
        output=None,
        status="idle",
    )

    response = client.post(
        "/api/export/update_cell_outputs",
        headers=HEADERS,
        json={
            "cellIdsToOutput": {
                cell_id: ["image/png", "data:image/png;base64,iVBORw0KGgo="]
            }
        },
    )

    assert response.status_code == 200
    assert response.json() == {"success": True}
    assert session.session_view.needs_export("ipynb")

    # Verify output was created
    cell_notification = session.session_view.cell_notifications[cell_id]
    assert cell_notification.output is not None
    assert cell_notification.output == CellOutput(
        channel=CellChannel.OUTPUT,
        mimetype="image/png",
        data="data:image/png;base64,iVBORw0KGgo=",
        timestamp=cell_notification.output.timestamp,
    )


@with_session(SESSION_ID)
def test_update_cell_outputs_missing_cell(client: TestClient) -> None:
    """Test updating cell outputs for non-existent cell logs warning."""
    response = client.post(
        "/api/export/update_cell_outputs",
        headers=HEADERS,
        json={
            "cellIdsToOutput": {
                "nonexistent_cell": ["image/png", "data:image/png;base64,test"]
            }
        },
    )

    # Should succeed but log a warning
    assert response.status_code == 200
    assert response.json() == {"success": True}


@with_session(SESSION_ID)
def test_update_cell_outputs_empty_request(client: TestClient) -> None:
    """Test updating cell outputs with empty cellIdsToOutput."""
    response = client.post(
        "/api/export/update_cell_outputs",
        headers=HEADERS,
        json={"cellIdsToOutput": {}},
    )

    # Should succeed even with empty request
    assert response.status_code == 200
    assert response.json() == {"success": True}


@with_session(SESSION_ID)
def test_export_pdf_endpoint(client: TestClient) -> None:
    from unittest.mock import AsyncMock, patch

    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = "test.py"

    render_pdf_mock = AsyncMock(return_value=b"mock_pdf_content")
    with patch(
        "marimo._server.api.endpoints.export.render_pdf",
        render_pdf_mock,
    ):
        response = client.post(
            "/api/export/pdf",
            headers=HEADERS,
            json={"webpdf": False},
        )

    assert response.status_code == 200
    assert response.content == b"mock_pdf_content"
    assert response.headers["content-type"] == "application/pdf"
    assert (
        response.headers["content-disposition"]
        == "attachment; filename*=UTF-8''test.pdf"
    )
    files = session.extensions.get(SessionVirtualFiles)
    assert files is not None
    render_pdf_mock.assert_awaited_once_with(
        PDFExportRequest(
            app=session.app_file_manager.app,
            session_view=session.session_view,
            options=PDFExportOptions(
                webpdf=False,
                preset="document",
                include_inputs=False,
            ),
        ),
        file_reader=files.read,
    )


@with_session(SESSION_ID)
def test_export_pdf_endpoint_uses_requested_options(
    client: TestClient,
) -> None:
    from unittest.mock import AsyncMock, patch

    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = "test.py"

    render_pdf_mock = AsyncMock(return_value=b"mock_pdf_content")
    with patch(
        "marimo._server.api.endpoints.export.render_pdf",
        render_pdf_mock,
    ):
        response = client.post(
            "/api/export/pdf",
            headers=HEADERS,
            json={
                "webpdf": True,
                "preset": "slides",
                "includeInputs": False,
                "includeOutputs": False,
            },
        )

    assert response.status_code == 200
    files = session.extensions.get(SessionVirtualFiles)
    assert files is not None
    render_pdf_mock.assert_awaited_once_with(
        PDFExportRequest(
            app=session.app_file_manager.app,
            session_view=None,
            options=PDFExportOptions(
                webpdf=True,
                preset="slides",
                include_inputs=False,
            ),
        ),
        file_reader=files.read,
    )


@with_session(SESSION_ID)
def test_export_pdf_endpoint_uses_browser_captured_outputs(
    client: TestClient,
) -> None:
    from unittest.mock import AsyncMock, patch

    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = "test.py"
    cell_id = CellId_t("test_cell")
    session.session_view.cell_notifications[cell_id] = CellNotification(
        cell_id=cell_id,
        output=CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="text/html",
            data="<marimo-slider></marimo-slider>",
        ),
        status="idle",
    )

    capture_response = client.post(
        "/api/export/update_cell_outputs",
        headers=HEADERS,
        json={
            "cellIdsToOutput": {
                cell_id: ["image/png", "data:image/png;base64,ZmFrZQ=="]
            }
        },
    )
    assert capture_response.status_code == 200

    render_pdf_mock = AsyncMock(return_value=b"mock_pdf_content")
    with (
        patch(
            "marimo._server.api.endpoints.export.render_pdf",
            render_pdf_mock,
        ),
        patch(
            "marimo._export._pdf_raster.collect_pdf_png_fallbacks",
            AsyncMock(
                return_value={cell_id: "data:image/png;base64,c2VydmVy"}
            ),
        ),
    ):
        response = client.post(
            "/api/export/pdf",
            headers=HEADERS,
            json={"webpdf": False, "includeOutputs": True},
        )

    assert response.status_code == 200
    render_request = render_pdf_mock.await_args.args[0]
    assert isinstance(render_request, PDFExportRequest)
    assert render_request.session_view is session.session_view
    assert render_request.png_fallbacks is None
    captured_output = render_request.session_view.cell_notifications[
        cell_id
    ].output
    assert captured_output is not None
    assert captured_output == CellOutput(
        channel=CellChannel.OUTPUT,
        mimetype="application/vnd.marimo+mimebundle",
        data={
            "text/html": "<marimo-slider></marimo-slider>",
            "image/png": "data:image/png;base64,ZmFrZQ==",
        },
        timestamp=captured_output.timestamp,
    )


@with_session(SESSION_ID)
def test_export_pdf_endpoint_returns_error_on_failure(
    client: TestClient,
) -> None:
    """Test PDF export endpoint returns error when export fails."""
    from unittest.mock import AsyncMock, patch

    session = get_session_manager(client).get_session(SESSION_ID)
    assert session
    session.app_file_manager.filename = "test.py"

    render_pdf_mock = AsyncMock(return_value=None)

    with patch(
        "marimo._server.api.endpoints.export.render_pdf",
        render_pdf_mock,
    ):
        response = client.post(
            "/api/export/pdf",
            headers=HEADERS,
            json={"webpdf": False},
        )

    assert response.status_code == 500
    assert "Failed to export PDF" in response.text
